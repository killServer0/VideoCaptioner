"""软件内反馈「附带日志」支持：收集当天的 app.log、诊断环境、脱敏、打包成附件与拼装 issue 正文。

用户点开反馈 → 默认勾选「附上当天的日志」→ 不改任何东西直接提交，维护者拿到的 issue 里就有：
* 一段折叠的「诊断信息」（版本/系统/CPU/内存/GPU/工具与版本/关键依赖/处理开关/磁盘/日志状态）；
* 当天日志正文：优先上传成 zip 附件并在正文给链接；上传不可用时内嵌 gzip+base64（<details> 折叠）；
  两者都不行时退回纯文本（截断到上限）。

为什么附件走仓库分支：``gh issue create`` 不支持附件；GitHub 的 issue 附件接口不接受经典 PAT。
所以 ``upload_attachment`` 用 git data API 把 zip 提交到本仓库的 ``feedback-attachments`` 分支并返回
raw 链接（不碰本地工作区）。所有步骤只读本地数据；失败时抛异常，由调用方降级，不影响发 issue。
"""

from __future__ import annotations

import base64
import gzip
import io
import os
import platform
import re
import subprocess
import sys
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from .utils.logger import LOG_LINE_RE, redact_log_text

DEFAULT_MAX_BYTES = 400_000            # 当天日志提取上限（字符）
INLINE_GZ_MAX_CHARS = 260_000          # 日志正文超过这个长度就不内嵌（改用上传/纯文本截断）
GITHUB_BODY_LIMIT = 64_000              # GitHub issue 正文上限 65536 字符，留余量

# --------------------------------------------------------------------------- 脱敏（路径/标识）
# 每条规则的「内层分组全部非捕获」，只在外层包一个命名组：合并后单遍扫描，按 lastgroup 分派后处理。
# 分支顺序即优先级：Windows 用户目录 → POSIX 用户目录 → 其它盘路径 → UNC → 邮箱 → 手机号。
_MASK_RULES = [
    ("m_win_user", r"(?i:\b[A-Za-z]:\\Users\\[^\\/\s\"'<>|]+)"),
    ("m_posix_user", r"(?i:\b[A-Za-z]:/Users/[^/\s\"'<>|]+)"),
    ("m_win_path", r"\b[A-Za-z]:\\(?!Users\\)(?:[^\\\s\"'<>|：;（）()，、]+\\)+[^\\\s\"'<>|：;（）()，、]*"),
    ("m_unc", r"\\\\[^\\\s]+\\[^\\\s]+"),
    ("m_email", r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"),
    ("m_phone", r"(?<!\d)1[3-9]\d{9}(?!\d)"),
]
_MASK_COMBINED = None


def _mask_regex():
    global _MASK_COMBINED
    if _MASK_COMBINED is None:
        import re as _re

        _MASK_COMBINED = _re.compile("|".join(f"(?P<{name}>{pattern})" for name, pattern in _MASK_RULES))
    return _MASK_COMBINED


def _mask_replace(m):
    kind = m.lastgroup
    val = m.group(0)
    if kind == "m_win_user":
        return val[0] + ":\\Users\\<user>"
    if kind == "m_posix_user":
        return val[0] + ":/Users/<user>"
    if kind == "m_win_path":
        rest = val[3:]
        last = rest.rsplit("\\", 1)[-1]
        return val[0] + ":\\<path>\\" + last
    if kind == "m_unc":
        return "\\\\<host>"
    if kind == "m_email":
        return "<email>"
    if kind == "m_phone":
        return "<phone>"
    return val


def mask_paths_and_identifiers(text: str) -> str:
    """附带日志前的隐私脱敏：用户名路径、其它盘的本地目录、UNC、邮箱、手机号；再叠加密钥类脱敏。"""
    if not text:
        return text
    out = _mask_regex().sub(_mask_replace, text)
    return redact_log_text(out)


# --------------------------------------------------------------------------- 当天日志提取
def local_today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


# 异常堆栈的续行形态：缩进行、Traceback 头、异常类行、异常链说明
_CONT_START_RE = re.compile(
    r"^(\s+|Traceback \(most recent call last\):|During handling of the above exception|"
    r"The above exception was the direct cause)"
)
_EXC_LINE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Warning|Interrupt|Exit|Failure)\b")


def _is_continuation(line: str) -> bool:
    if not line.strip():
        return True  # 空行跟随上一条记录
    return bool(_CONT_START_RE.match(line) or _EXC_LINE_RE.match(line.strip()))


def extract_day_log(text: str, day: str = "") -> str:
    """取出 app.log 里某一天（默认今天）的记录。

    一行以 ``YYYY-MM-DD`` 开头算一条记录；紧跟其后的异常堆栈续行（缩进行 / ``Traceback …`` / ``XxxError: …``）
    属于前一条记录，前一条在目标日期内就一起保留。其余没有时间戳的行（旧版日志的 INFO / 代码里的 print
    等）无法判断日期，一律不猜测、不纳入，避免把别的日子的内容混进「今天」。
    """
    day = day or local_today()
    out: list[str] = []
    keep = False
    for line in (text or "").splitlines():
        m = LOG_LINE_RE.match(line)
        if m:
            keep = m.group(1) == day
            if keep:
                out.append(line)
        elif keep and _is_continuation(line):
            out.append(line)
    while out and not out[-1].strip():
        out.pop()
    return "\n".join(out)


@dataclass
class LogSnapshot:
    day: str = ""
    text: str = ""
    source_bytes: int = 0
    source_lines: int = 0
    day_lines: int = 0
    day_records: int = 0
    truncated: bool = False
    error: str = ""
    entry_counts: dict = field(default_factory=dict)

    @property
    def available(self) -> bool:
        return bool(self.text.strip())


def read_log_text(log_path: Optional[Path] = None) -> str:
    if log_path is None:
        from videocaptioner import config as _config

        log_path = Path(_config.LOG_PATH) / "app.log"
    try:
        data = Path(log_path).read_bytes()
    except OSError:
        return ""
    return data.decode("utf-8", errors="replace")


def collect_log_snapshot(
    *, day: str = "", log_path: Optional[Path] = None, text: Optional[str] = None,
    max_chars: int = DEFAULT_MAX_BYTES,
) -> LogSnapshot:
    """取当天日志 + 统计（纯读取；不改文件、不新建 handler）。"""
    day = day or local_today()
    snap = LogSnapshot(day=day)
    raw = read_log_text(log_path) if text is None else text
    if raw == "":
        snap.error = "没有找到日志（可能还没产生日志）"
        return snap
    snap.source_bytes = len(raw.encode("utf-8", errors="replace"))
    snap.source_lines = raw.count("\n") + (0 if raw.endswith("\n") or not raw else 1)
    today = extract_day_log(raw, day)
    records = [ln for ln in today.splitlines() if LOG_LINE_RE.match(ln)]
    snap.day_records = len(records)
    for ln in records:
        m = re.search(r" - (DEBUG|INFO|WARNING|ERROR|CRITICAL) - ", ln)
        if m:
            snap.entry_counts[m.group(1)] = snap.entry_counts.get(m.group(1), 0) + 1
    snap.day_lines = len(today.splitlines())
    # 先截断（只留要附带的头尾），再脱敏：10MB 的当天日志只需要脱敏 ≤max_chars 的文本
    if len(today) > max_chars:
        head = today[: int(max_chars * 0.35)]
        cut = head.rfind("\n")
        if cut > 0:
            head = head[:cut]
        tail = today[-int(max_chars * 0.6):]
        nl = tail.find("\n")
        if 0 <= nl < len(tail) - 1:
            tail = tail[nl + 1:]
        today = head + "\n…（中间部分过长已省略，完整版请查看附件或本机日志）…\n" + tail
        snap.truncated = True
    snap.text = mask_paths_and_identifiers(today)
    return snap


# --------------------------------------------------------------------------- 诊断摘要
def _safe(fn: Callable, default=""):
    try:
        r = fn()
        return default if r is None else r
    except Exception:  # noqa: BLE001
        return default


def _dir_writable(path: Path) -> Optional[bool]:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".feedback_write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except Exception:  # noqa: BLE001
        return False


def tool_version(label: str, path: str, timeout: float = 4.0) -> str:
    """ffmpeg/ffprobe/7z 的版本短串（跑一次 ``-version``；超时/失败返回空串）。"""
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        proc = subprocess.run([path, "-version"], capture_output=True, timeout=timeout, creationflags=flags)
        text = ((proc.stdout or b"") + (proc.stderr or b"")).decode("utf-8", "replace")
        first = text.splitlines()[0] if text.strip() else ""
        if label in ("ffmpeg", "ffprobe"):
            m = re.search(r"version\s+(\S+)", first)
            return m.group(1)[:24] if m else first[:40]
        m = re.search(r"Version\s+([\d.]+)", text)
        return m.group(1) if m else first[:40]
    except Exception:  # noqa: BLE001
        return ""


def _ui_prefs() -> str:
    """只取不含敏感信息的界面偏好：主题 / 语言 / 缩放。取不到跳过。"""
    try:
        from videocaptioner.ui.common.config import cfg

        out = []
        for label, key in (("主题", "theme"), ("语言", "language"), ("缩放", "dpiScale")):
            item = getattr(cfg, key, None)
            if item is None:
                continue
            v = _safe(lambda item=item: cfg.get(item), None)
            if hasattr(v, "name"):
                v = v.name
            elif hasattr(v, "value"):
                v = v.value
            out.append(f"{label}={v}")
        return "，".join(out)
    except Exception:  # noqa: BLE001
        return ""


def _deps_versions() -> str:
    mods = [
        ("Pillow", "PIL", "__version__"), ("requests", "requests", "__version__"),
        ("httpx", "httpx", "__version__"), ("openai", "openai", "__version__"),
        ("edge_tts", "edge_tts", "__version__"), ("fontTools", "fontTools", "version"),
        ("PyQt5", "PyQt5.QtCore", "PYQT_VERSION_STR"),
    ]
    out = []
    for label, mod, attr in mods:
        try:
            m = __import__(mod, fromlist=[attr])
            v = getattr(m, attr, "?")
            out.append(f"{label}={v}")
        except Exception:  # noqa: BLE001
            out.append(f"{label}=未安装")
    return "，".join(out)


def _process_modes() -> str:
    try:
        from videocaptioner.ui.common.config import cfg

        out = []
        for label, key in (("字幕校正", "need_optimize"), ("字幕翻译", "need_translate"), ("字幕分割", "need_split")):
            item = getattr(cfg, key, None)
            if item is not None:
                out.append(f"{label}={_safe(lambda item=item: cfg.get(item), '?')}")
        return "，".join(out)
    except Exception:  # noqa: BLE001
        return ""


def collect_diagnostics(
    *, app_version: str = "", log_path: Optional[Path] = None, include_tools: bool = True,
    include_gpu: bool = True, include_disk: bool = True,
) -> list:
    """收集排查 bug 的环境/状态信息，返回 [(标题, 值), ...]。只读；单项失败不影响其它项。"""
    items: list = []
    from videocaptioner import config as _config

    ver = app_version or _safe(lambda: _config.VERSION, "?")
    items.append(("软件版本", str(ver)))
    items.append(("运行方式", "安装包/冻结版" if getattr(sys, "frozen", False) else "源码运行"))
    items.append(("Python", _safe(lambda: platform.python_version(), "?")))
    qt = _safe(lambda: __import__("PyQt5.QtCore", fromlist=["QT_VERSION_STR"]).QT_VERSION_STR, "")
    if qt:
        items.append(("Qt", str(qt)))
    items.append(("操作系统", _safe(lambda: f"{platform.system()} {platform.release()} (build {platform.version()})", "?")))
    items.append(("系统架构", _safe(lambda: platform.machine(), "?")))
    items.append(("CPU", _safe(lambda: f"{platform.processor() or '?'} ({os.cpu_count() or '?'} 逻辑核心)")))

    def _mem():
        import psutil

        vm = psutil.virtual_memory()
        return f"总计 {vm.total / 1024**3:.1f} GB，可用 {vm.available / 1024**3:.1f} GB（已用 {vm.percent:.0f}%）"

    items.append(("内存", _safe(_mem, "（无法读取）")))
    if include_gpu:
        def _gpu():
            import GPUtil

            gpus = GPUtil.getGPUs()
            if not gpus:
                return "未检测到 NVIDIA GPU"
            return "；".join(f"{g.name} {g.memoryTotal:.0f}MB 显存，驱动 {g.driver}" for g in gpus)

        items.append(("GPU", _safe(_gpu, "（GPUtil 不可用 / 无 NVIDIA 驱动）")))
    prefs = _safe(_ui_prefs, "")
    if prefs:
        items.append(("界面设置", prefs))
    if include_tools:
        def _tools():
            from videocaptioner.core.media_pipeline import tool_finder as tf

            out = []
            for label, fn in (("ffmpeg", tf.find_ffmpeg), ("ffprobe", tf.find_ffprobe), ("7z", tf.find_7z)):
                p = _safe(fn, None)
                if not p:
                    out.append(f"{label}=未找到")
                    continue
                ver = _safe(lambda p=p, label=label: tool_version(label, p), "")
                out.append(f"{label}={p}" + (f"（{ver}）" if ver else ""))
            return "；".join(out)

        items.append(("外部工具", _safe(_tools, "（未知）")))
    items.append(("关键依赖", _safe(_deps_versions, "（无法读取）")))
    modes = _safe(_process_modes, "")
    if modes:
        items.append(("处理开关", modes))
    if include_disk:
        def _disk():
            import psutil

            out = []
            for part in psutil.disk_partitions(all=False):
                try:
                    u = psutil.disk_usage(part.mountpoint)
                    if u.total > 0:
                        out.append(f"{part.mountpoint} 剩余 {u.free / 1024**3:.1f}/{u.total / 1024**3:.1f} GB")
                except Exception:  # noqa: BLE001
                    pass
            return "；".join(out[:6])

        items.append(("磁盘", _safe(_disk, "（无法读取）")))
    items.append(("数据目录可写", {True: "是", False: "否"}.get(_safe(lambda: _dir_writable(Path(_config.APPDATA_PATH)), None), "未知")))
    lp = Path(log_path) if log_path is not None else Path(_config.LOG_PATH) / "app.log"

    def _logstat():
        if not lp.exists():
            return "无日志文件"
        st = lp.stat()
        return f"{st.st_size / 1024:.0f} KB，最后写入 {datetime.fromtimestamp(st.st_mtime).strftime('%Y-%m-%d %H:%M:%S')}"

    items.append(("日志文件", _safe(_logstat, "（无法读取）")))
    # 诊断值里可能带路径（如 ffmpeg 在用户目录下）：附带前统一做脱敏
    return [(k, mask_paths_and_identifiers(str(v))) for k, v in items]


# --------------------------------------------------------------------------- 打包
def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S") + f"-{os.getpid()}"


def truncate_for_inline(text: str, budget: int) -> str:
    """把一段日志截断到 budget 字符以内：保留开头 35% 与最新部分，中间用省略标记（纯函数）。"""
    text = text or ""
    if budget <= 0:
        return ""
    if len(text) <= budget:
        return text
    marker_tpl = "\n…（日志过长，已省略中间的 {n} 个字符；完整内容请查看本机日志文件）…\n"
    reserve = len(marker_tpl.format(n=10**9))
    avail = budget - reserve
    if avail <= 50:
        return ""
    head_len = int(avail * 0.35)
    head = text[:head_len]
    cut = head.rfind("\n")
    if cut > 0:
        head = head[:cut]
    tail_budget = avail - len(head)
    tail = text[len(text) - tail_budget:]
    nl = tail.find("\n")
    if nl >= 0 and nl < len(tail) - 1:
        tail = tail[nl + 1:]
    omitted = max(0, len(text) - len(head) - len(tail))
    return head + marker_tpl.format(n=omitted) + tail


def build_log_zip(snapshot_text: str, diagnostics: list, day: str, extra_files: Optional[dict] = None) -> bytes:
    """打包 zip：``log-<day>.txt``（当天日志，已脱敏）+ ``diagnostics.txt``。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        zf.writestr(f"log-{day}.txt", (snapshot_text or "").encode("utf-8"))
        diag = "\n".join(f"{k}: {v}" for k, v in (diagnostics or []))
        zf.writestr("diagnostics.txt", (diag + "\n").encode("utf-8"))
        for name, content in (extra_files or {}).items():
            zf.writestr(name, content if isinstance(content, bytes) else str(content).encode("utf-8"))
    return buf.getvalue()


def wrap_base64(data: bytes, width: int = 76) -> str:
    s = base64.b64encode(data).decode("ascii")
    return "\n".join(s[i : i + width] for i in range(0, len(s), width))


# --------------------------------------------------------------------------- GitHub 附件上传（git data API）
class AttachmentUploadError(RuntimeError):
    pass


def _api_base() -> str:
    from . import feedback as fb

    return fb.GITHUB_API


def _gh_headers(token: str) -> dict:
    return {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "VideoCaptioner-feedback",
    }


def attachment_path(day: str, stamp: str) -> str:
    return f"feedback-logs/{day}/{stamp}.zip"


def public_attachment_url(repo: str, day: str, stamp: str, branch: str = "feedback-attachments") -> str:
    return f"https://raw.githubusercontent.com/{repo}/{branch}/{attachment_path(day, stamp)}"


def upload_attachment(
    zip_bytes: bytes, *, token: str, day: str, stamp: str, owner_repo: str = "", branch: str = "feedback-attachments",
    session=None, timeout: float = 30.0,
) -> str:
    """把 zip 提交到仓库附件分支（git data API），返回公开可下链接；失败抛 AttachmentUploadError。"""
    import requests

    from . import feedback as fb

    if not token:
        raise AttachmentUploadError("没有 GitHub 令牌")
    repo = owner_repo or fb._default_owner_repo()
    api = _api_base()
    h = _gh_headers(token)
    own = session is None
    sess = session or requests.Session()

    def _call(method, url, **kw):
        r = sess.request(method, url, headers=h, timeout=timeout, **kw)
        if r.status_code >= 400:
            try:
                msg = r.json().get("message", "")
            except Exception:  # noqa: BLE001
                msg = r.text[:200]
            raise AttachmentUploadError(f"{method} {url.split('/repos/')[-1][:70]} → HTTP {r.status_code}: {msg[:160]}")
        return r.json()

    try:
        repo_url = f"{api}/repos/{repo}"
        try:
            info = _call("GET", repo_url)
            default_branch = info.get("default_branch") or "master"
        except AttachmentUploadError:
            default_branch = "master"  # fake/简化 API 未提供 repo 元数据时按 master 处理
        ref = None
        r = sess.get(f"{repo_url}/git/ref/heads/{branch}", headers=h, timeout=timeout)
        if r.status_code == 200:
            ref = r.json()
            parent_sha = ref["object"]["sha"]
        elif r.status_code in (404, 409):
            base_ref = _call("GET", f"{repo_url}/git/ref/heads/{default_branch}")
            parent_sha = base_ref["object"]["sha"]
        else:
            raise AttachmentUploadError(f"GET refs/heads/{branch} → HTTP {r.status_code}")
        base_sha = _call("GET", f"{repo_url}/git/commits/{parent_sha}")["tree"]["sha"]
        blob = _call("POST", f"{repo_url}/git/blobs", json={"content": base64.b64encode(zip_bytes).decode("ascii"), "encoding": "base64"})
        rel = attachment_path(day, stamp)
        tree = _call("POST", f"{repo_url}/git/trees", json={"base_tree": base_sha, "tree": [{"path": rel, "mode": "100644", "type": "blob", "sha": blob["sha"]}]})
        commit = _call("POST", f"{repo_url}/git/commits", json={"message": f"feedback log attachment {day} {stamp}", "tree": tree["sha"], "parents": [parent_sha]})
        if ref is not None:
            _call("PATCH", f"{repo_url}/git/refs/heads/{branch}", json={"sha": commit["sha"], "force": False})
        else:
            try:
                _call("POST", f"{repo_url}/git/refs", json={"ref": f"refs/heads/{branch}", "sha": commit["sha"]})
            except AttachmentUploadError:
                _call("PATCH", f"{repo_url}/git/refs/heads/{branch}", json={"sha": commit["sha"], "force": False})
        return public_attachment_url(repo, day, stamp, branch=branch)
    except AttachmentUploadError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise AttachmentUploadError(f"{type(exc).__name__}: {exc}") from exc
    finally:
        if own:
            sess.close()


# --------------------------------------------------------------------------- issue 正文拼装
def build_inline_gz(day_log: str) -> str:
    """上传不可用时的退路：当天日志 gzip 压缩后 base64 成文本。"""
    data = gzip.compress((day_log or "").encode("utf-8"), compresslevel=9)
    return wrap_base64(data)


def decode_inline_gz(b64: str) -> str:
    raw = base64.b64decode("".join((b64 or "").split()))
    return gzip.decompress(raw).decode("utf-8")


def render_issue_body(
    user_body: str, *, env_text: str = "", diag_items: Optional[list] = None, day_log: str = "",
    log_meta: Optional[dict] = None, attachment_url: str = "", inline_gz: str = "",
) -> str:
    """组装最终 issue 正文（纯函数）：用户正文 → 环境行 → 勾选了日志时的折叠区。"""
    parts = [(user_body or "").strip()]
    tail = (env_text or "").strip()
    if tail:
        parts.append("---\n" + tail)
    if diag_items is not None or day_log or attachment_url or inline_gz:
        meta = log_meta or {}
        block = ["### 附带的日志与诊断信息", ""]
        summary_bits = []
        if meta.get("day_records") or meta.get("day_lines"):
            summary_bits.append(f"当天共 {meta.get('day_records', 0)} 条记录 / {meta.get('day_lines', 0)} 行")
            if meta.get("truncated"):
                summary_bits.append("正文过长已截断，完整版见附件")
        if meta.get("entry_counts"):
            summary_bits.append("包含 " + "、".join(f"{k} {v}" for k, v in sorted(meta["entry_counts"].items())))
        if meta.get("available") is False:
            block.append(f"- 当天日志（{meta.get('day') or local_today()}）：未找到可附带的日志（可能今天还没有日志，或日志文件不可读）")
        elif meta.get("day"):
            block.append(f"- 日志日期：{meta['day']}" + (f"（{'；'.join(summary_bits)}）" if summary_bits else "（今天还没有日志记录）"))
        elif summary_bits:
            block.append("- 日志概况：" + "；".join(summary_bits))
        if attachment_url:
            block.append(f"- 当天日志附件（zip，含 diagnostics.txt）：{attachment_url}")
        elif inline_gz:
            block.append("- 当天日志附件：无法上传文件，已压缩内嵌在下方代码块中（保存为 `.txt.gz` 用 gzip 解压即可看到原文）")
        if diag_items:
            block += ["", "<details><summary>诊断信息（点击展开）</summary>", "", "```text"]
            block += [f"{k}: {v}" for k, v in diag_items]
            block += ["```", "</details>"]
        if day_log:
            block += ["", "<details><summary>当天的日志（点击展开，已脱敏）</summary>", "", "```text", day_log, "```", "</details>"]
        elif inline_gz:
            block += ["", "<details><summary>当天日志（gzip+base64）</summary>", "", "```text", inline_gz, "```", "</details>"]
        parts.append("\n".join(block))
    return "\n\n".join(p for p in parts if p)


__all__ = [
    "DEFAULT_MAX_BYTES",
    "GITHUB_BODY_LIMIT",
    "INLINE_GZ_MAX_CHARS",
    "AttachmentUploadError",
    "LogSnapshot",
    "attachment_path",
    "build_inline_gz",
    "build_log_zip",
    "collect_diagnostics",
    "collect_log_snapshot",
    "decode_inline_gz",
    "extract_day_log",
    "local_today",
    "mask_paths_and_identifiers",
    "public_attachment_url",
    "redact_log_text",
    "render_issue_body",
    "tool_version",
    "truncate_for_inline",
    "upload_attachment",
    "wrap_base64",
]
