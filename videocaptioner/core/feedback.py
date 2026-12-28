"""软件内「提供反馈」核心逻辑：用官方 GitHub CLI（gh）登录并在仓库里创建 issue。

工作方式
--------
* **登录**：软件调用 ``gh auth login --web``（OAuth 设备码）。用户只在自己的浏览器里确认授权，
  软件看不到、也不保存 GitHub 密码；成功后令牌由 gh 自己存进本机凭据存储（Windows 为凭据管理器），
  之后 ``gh auth logout`` 可退出。
* **gh 输出一律按 UTF-8 解码**：gh 输出里有 ``✓`` 这类 UTF-8 字符，而冻结后的 Windows 程序默认按
  GBK(cp936) 解码子进程文本，``text=True`` 会解码失败把「已登录」误判成「未登录」——所有子进程
  输出统一走 :func:`_run_capture`（UTF-8 + errors="replace"）。
* **登录态用本地快路径**：``gh auth token`` 只读本机凭据存储（约 0.1 秒）；``gh auth status`` 会联网
  校验令牌，实测要 0.7~5 秒，以前在点击回调里同步调用导致界面卡顿，现在默认不再调用它。
* **准备 gh**：优先用本机已有的（PATH / 默认安装目录）；没有就下载 GitHub 官方 release 压缩包到
  ``BIN_PATH/gh_cli``，先核对 GitHub 提供的 SHA-256 再解压出 ``gh``，校验不过不落盘、不执行。
* **发 issue**：正文写进临时文件再用 ``gh issue create -F <文件>`` 提交（标题/正文里的中文、引号、
  换行都不经过 shell）；成功时 gh 返回 issue 链接。正文末尾会附上版本与系统信息（用户可见、可删）。
* **发之前预检**：``gh repo view --json hasIssuesEnabled``；仓库关了 Issues 时提前说明原因。
* **记住用户的选择**：``state.json`` 里只存 ``{"mode": "ask" | "github" | "browser"}``（最多加登录名），
  **不存任何令牌**。选过一次「不登录」后，后续点反馈直接打开网页；选过登录则直接弹填写框。

本模块只做「纯逻辑 + 少量本地文件操作」，不依赖 Qt，方便单测；界面在
``ui/components/FeedbackDialog.py``。
"""

from __future__ import annotations

import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Tuple

from .utils.logger import setup_logger

logger = setup_logger("core.feedback")

GITHUB_API = "https://api.github.com"
GH_CLI_REPO = "cli/cli"
GH_LOGIN_URL = "https://github.com/login/device"

MODE_ASK = "ask"          # 还没选过 / 退出登录后重新询问
MODE_GITHUB = "github"    # 登录 GitHub，在软件内填写并提交
MODE_BROWSER = "browser"  # 不登录，后续点反馈直接打开 issues 网页


# --------------------------------------------------------------------------- 仓库定位
def _default_owner_repo() -> str:
    from .update.updater import OWNER_REPO

    return OWNER_REPO


# --------------------------------------------------------------------------- gh 定位
def _config():
    from videocaptioner import config

    return config


# --------------------------------------------------------------------------- 记住用户的选择
def state_path() -> Path:
    """``APPDATA_PATH/feedback/state.json``：只记选择（ask/github/browser）与登录名，不含令牌。"""
    return Path(_config().APPDATA_PATH) / "feedback" / "state.json"


def load_state() -> dict:
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 - 没文件/损坏都当没选过
        return {}


def get_mode() -> str:
    mode = str(load_state().get("mode") or MODE_ASK)
    return mode if mode in (MODE_ASK, MODE_GITHUB, MODE_BROWSER) else MODE_ASK


def set_mode(mode: str, login: str = "") -> None:
    """保存用户的选择（不用选时就传 MODE_ASK 清除）。只写模式与（可选的）登录名。"""
    if mode not in (MODE_ASK, MODE_GITHUB, MODE_BROWSER):
        mode = MODE_ASK
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"mode": mode}
    if login and mode == MODE_GITHUB:
        data["login"] = login
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def gh_candidates() -> list[Path]:
    """系统上可能已存在的 gh.exe（按优先级）。"""
    out: list[Path] = []
    exe = "gh.exe" if os.name == "nt" else "gh"
    which = shutil.which("gh")
    if which:
        out.append(Path(which))
    if os.name == "nt":
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        pfx86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        local = os.environ.get("LOCALAPPDATA", "")
        out += [Path(pf) / "GitHub CLI" / exe, Path(pfx86) / "GitHub CLI" / exe]
        if local:
            out.append(Path(local) / "GitHub CLI" / exe)
    else:
        out += [Path("/usr/local/bin") / exe, Path("/usr/bin") / exe, Path("/opt/homebrew/bin") / exe]
    return out


def our_gh_dir() -> Path:
    """软件自己下载的 gh 放这里（不写入安装目录，升级只换程序文件）。"""
    return Path(_config().BIN_PATH) / "gh_cli"


def our_gh_path() -> Path:
    return our_gh_dir() / ("gh.exe" if os.name == "nt" else "gh")


def find_gh() -> Optional[str]:
    # 显式环境变量（测试 / 高级用户指定自己的 gh）；指向不存在的文件时退回自动查找
    env = os.environ.get("VIDEOCAPTIONER_GH_PATH", "").strip().strip('"')
    if env and Path(env).is_file():
        return env
    for p in [our_gh_path()] + gh_candidates():
        try:
            if p.is_file():
                return str(p)
        except OSError:
            continue
    return None


def _no_window() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _run_capture(args, *, timeout: float = 30.0, input_text: Optional[str] = None, env: Optional[dict] = None):
    """跑一个外部命令并按 UTF-8 取回文本输出（与系统区域设置无关）。

    ``text=True`` 不指定编码时 Windows 会按 ANSI 代码页（中文系统是 GBK）解码；gh 输出含 ``✓``
    等 UTF-8 字符会抛 UnicodeDecodeError，导致把已登录误判为未登录。这里统一 UTF-8 + 替换坏字节。
    """
    kwargs = {
        "capture_output": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
        "env": env if env is not None else _env_without_gh_token(),
        "creationflags": _no_window(),
    }
    if input_text is not None:
        kwargs["input"] = input_text
    return subprocess.run(list(args), **kwargs)


_GH_VERSION_CACHE: dict = {}
# check_auth 的内存缓存：key=(gh 路径, hosts.yml mtime/size)，20 秒内同一状态直接返回，避免每次点反馈都起子进程
_AUTH_CACHE: dict = {"key": None, "state": None, "at": 0.0}
_AUTH_CACHE_TTL = 20.0


def invalidate_auth_cache() -> None:
    """清掉登录态内存缓存（登录/退出后调用）。"""
    _AUTH_CACHE.update({"key": None, "state": None, "at": 0.0})


def _auth_cache_key(path: str):
    try:
        st = os.stat(gh_config_dir() / "hosts.yml")
        return (path, st.st_mtime_ns, st.st_size)
    except OSError:
        return (path, None, None)


def remember_logged_in(login: str = "", gh_path: str = "") -> None:
    """提交成功后调用：记住「github 模式 + 账号名」，并立刻更新内存里的登录态缓存（零子进程、零等待）。"""
    path = gh_path or find_gh() or ""
    try:
        set_mode(MODE_GITHUB, login=login or "")
    except Exception:  # noqa: BLE001
        logger.debug("保存反馈方式失败", exc_info=True)
    prev = _AUTH_CACHE.get("state")
    version = prev.version if prev is not None and prev.version else (gh_version(path) if path else "")
    if path:
        state = AuthState(installed=True, logged_in=True, login=login or "", version=version, gh_path=path)
        _AUTH_CACHE.update({"key": _auth_cache_key(path), "state": state, "at": time.monotonic()})


def gh_version(gh_path: str) -> str:
    """``gh version 2.100.0 (2026-….)`` → ``2.100.0``；取不到返回空。按文件 mtime/size 缓存。"""
    sig = None
    try:
        st = os.stat(gh_path)
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        pass
    hit = _GH_VERSION_CACHE.get(gh_path)
    if hit is not None and sig is not None and hit[0] == sig:
        return hit[1]
    try:
        proc = _run_capture([gh_path, "--version"], timeout=20)
    except Exception:  # noqa: BLE001
        return ""
    m = re.search(r"gh version\s+v?([0-9][0-9.]*)", (proc.stdout or "") + (proc.stderr or ""))
    version = m.group(1) if m else ""
    if sig is not None and version:
        _GH_VERSION_CACHE[gh_path] = (sig, version)
    return version


def gh_config_dir() -> Path:
    """gh 自己的配置目录（hosts.yml 所在处）。支持 GH_CONFIG_DIR 覆盖（测试隔离也用这个）。"""
    env = os.environ.get("GH_CONFIG_DIR", "").strip().strip('"')
    if env:
        return Path(env)
    if os.name == "nt":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "GitHub CLI"
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return (Path(xdg) if xdg else Path.home() / ".config") / "gh"


def parse_hosts_active_login(text: str, host: str = "github.com") -> str:
    """从 gh 的 hosts.yml 文本里取该主机的活动账号名（只读 ``user:`` 一行，不碰令牌字段）。"""
    in_block = False
    login = ""
    for raw in (text or "").splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if not raw[0].isspace():
            in_block = raw.strip().rstrip(":").strip("'\"") == host
            continue
        if in_block:
            m = re.match(r"^\s+user:\s*(\S+)\s*$", raw)
            if m:
                login = m.group(1).strip("'\"")
    return login


def active_login(gh_path: Optional[str] = None) -> str:
    """本机当前登录的 GitHub 账号名（读 gh 的 hosts.yml；拿不到返回空）。"""
    try:
        text = (gh_config_dir() / "hosts.yml").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return parse_hosts_active_login(text)


# --------------------------------------------------------------------------- 登录状态
@dataclass
class AuthState:
    installed: bool = False
    logged_in: bool = False
    login: str = ""
    version: str = ""
    gh_path: str = ""
    error: str = ""

    @property
    def summary(self) -> str:
        if not self.installed:
            return "未安装 GitHub CLI（首次使用会自动下载）"
        if self.logged_in:
            return f"已登录：{self.login or '（未知账号）'}"
        return "GitHub CLI 已就绪，尚未登录"


def _env_without_gh_token() -> dict:
    env = dict(os.environ)
    # 用户自己 shell 里 export 的 GH_TOKEN 不参与「本软件里的登录状态」，避免把系统环境说成软件设置
    for key in ("GH_TOKEN", "GITHUB_TOKEN"):
        env.pop(key, None)
    return env


def parse_gh_auth_output(text: str) -> Tuple[bool, str]:
    """解析 ``gh auth status`` 输出：返回 (是否已登录, 账号名)。"""
    body = text or ""
    m = re.search(r"Logged in to\s+\S+\s+account\s+(\S+)", body)
    if m and "not logged" not in body.lower():
        return True, m.group(1)
    m = re.search(r"account\s+(\S+)\s+\(.*?active account", body)
    if m:
        return True, m.group(1)
    return False, ""


def check_auth(gh_path: Optional[str] = None, *, verify: bool = False) -> AuthState:
    """检查本机 gh 是否已登录 GitHub。

    默认走本地快路径：``gh auth token`` 只读本机凭据（约 0.1 秒）→ 有令牌即视为已登录，账号名读
    gh 的 hosts.yml（拿不到时退回上次记住的登录名）。不再默认调用会联网的 ``gh auth status``（0.7~5 秒，
    以前在点击回调里同步执行导致界面卡顿）。``verify=True`` 时才额外用 ``gh auth status`` 核对账号名；
    若它明确说「未登录」则以它为准，网络错误则保留本地令牌的判断。令牌是否仍有效由提交时 GitHub 的
    401 响应最终判定（会给出重新登录指引）。
    """
    path = gh_path or find_gh()
    if not path:
        return AuthState(installed=False)
    key = _auth_cache_key(path)
    if not verify and _AUTH_CACHE["state"] is not None and _AUTH_CACHE["key"] == key and (
        time.monotonic() - _AUTH_CACHE["at"] < _AUTH_CACHE_TTL
    ):
        cached = _AUTH_CACHE["state"]
        return AuthState(
            installed=cached.installed, logged_in=cached.logged_in, login=cached.login,
            version=cached.version, gh_path=cached.gh_path, error=cached.error,
        )
    version = gh_version(path)
    token = get_token(path)
    if not token:
        state = AuthState(installed=True, logged_in=False, version=version, gh_path=path)
        if not verify:
            _AUTH_CACHE.update({"key": key, "state": state, "at": time.monotonic()})
        return state
    login = active_login(path)
    if not login:
        try:
            remembered = str(load_state().get("login") or "")
        except Exception:  # noqa: BLE001
            remembered = ""
        login = remembered
    if verify:
        try:
            proc = _run_capture([path, "auth", "status"], timeout=30, env=_env_without_gh_token())
            text = (proc.stdout or "") + (proc.stderr or "")
            logged, parsed = parse_gh_auth_output(text)
            if logged:
                login = parsed or login
            elif "not logged" in text.lower():
                return AuthState(installed=True, logged_in=False, version=version, gh_path=path)
        except Exception as exc:  # noqa: BLE001
            logger.warning("gh auth status 核对失败（保留本地判断）：%s", exc)
    state = AuthState(installed=True, logged_in=True, login=login, version=version, gh_path=path)
    _AUTH_CACHE.update({"key": key, "state": state, "at": time.monotonic()})
    return state


def get_token(gh_path: Optional[str] = None) -> str:
    """取当前 gh 登录的令牌（只在本机临时用于调用 API，不落盘、不记日志）。"""
    path = gh_path or find_gh()
    if not path:
        return ""
    try:
        proc = _run_capture([path, "auth", "token"], timeout=30)
    except Exception:  # noqa: BLE001
        return ""
    token = (proc.stdout or "").strip()
    return token if proc.returncode == 0 else ""


def logout(gh_path: Optional[str] = None, user: str = "") -> Tuple[bool, str]:
    """退出本机 GitHub CLI 的 github.com 登录（只删本地凭证）。"""
    path = gh_path or find_gh()
    if not path:
        return False, "没找到 GitHub CLI"
    cmd = [path, "auth", "logout", "--hostname", "github.com"]
    if user:
        cmd += ["--user", user]
    try:
        proc = _run_capture(cmd, input_text="\n", timeout=30)
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"
    ok = proc.returncode == 0
    if ok:
        invalidate_auth_cache()
    return ok, "" if ok else ((proc.stderr or proc.stdout or "").strip()[:300])


def start_login_web(gh_path: Optional[str] = None) -> subprocess.Popen:
    """开始设备码登录（gh 自己会打开浏览器并把一次性码复制到剪贴板）。

    返回正在跑的进程；调用方负责读输出、判断成功/失败（见 :func:`login_succeeded`）。
    """
    path = gh_path or find_gh()
    if not path:
        raise FileNotFoundError("没找到 GitHub CLI")
    return subprocess.Popen(
        [path, "auth", "login", "--hostname", "github.com", "--web", "--git-protocol", default_git_protocol(),
         "--skip-ssh-key", "--clipboard"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
        env=_env_without_gh_token(),
        creationflags=_no_window() | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
    )


def login_already_done(output: str) -> bool:
    """gh 在「该账号已登录」时也会失败退出，这种要当成成功。"""
    text = (output or "").lower()
    return "already logged" in text or "already authenticated" in text or "logged in to github.com account" in text


def parse_login_from_output(text: str) -> str:
    """从登录/状态输出里取账号名：``✓ Logged in as TestOcto`` → ``TestOcto``。"""
    m = re.search(r"logged in as\s+([A-Za-z0-9][A-Za-z0-9-]*)", text or "", re.IGNORECASE)
    return m.group(1) if m else ""


def login_succeeded(proc_output: str) -> bool:
    text = (proc_output or "").lower()
    return "logged in as" in text or "authentication complete" in text


# --------------------------------------------------------------------- 用 gh 直接发 issue
def create_issue_via_gh(
    gh_path: str,
    title: str,
    body: str,
    *,
    owner_repo: str = "",
    timeout: float = 60.0,
) -> IssueResult:
    """用 ``gh issue create -F <文件>`` 发 issue。

    ``--body`` 会让正文里的引号/换行/中文在命令行里出问题，所以正文一律走临时文件（``-F``）。
    """
    repo = owner_repo or _default_owner_repo()
    title = (title or "").strip()
    if not title:
        return IssueResult(ok=False, message="请填写 issue 标题")
    fd, path = tempfile.mkstemp(prefix="vcfb_", suffix=".md")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(body or "")
        try:
            proc = _run_capture([gh_path, "issue", "create", "-R", repo, "-t", title, "-F", path], timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            return IssueResult(ok=False, message=f"无法启动 GitHub CLI：{type(exc).__name__}: {exc}")
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    out = ((proc.stdout or "") + (proc.stderr or "")).strip()
    if proc.returncode == 0:
        m = re.search(r"https://github\.com/[^\s]+/issues/(\d+)", out)
        number = int(m.group(1)) if m else 0
        url = m.group(0) if m else ""
        return IssueResult(ok=True, number=number, url=url)
    return IssueResult(ok=False, message=explain_gh_error(out))


def explain_gh_error(text: str) -> str:
    """把 gh 的报错翻成能照着做的中文。"""
    raw = (text or "").strip()
    low = raw.lower()
    if "disabled issues" in low or "has disabled issues" in low:
        return (
            "该仓库已关闭 issue 功能，无法在这里提交。"
            "需要仓库维护者在 GitHub 仓库 Settings → Features 中勾选 Issues 后才能收到反馈。"
        )
    if "authentication" in low or "not logged" in low or "gh auth login" in low or "401" in low:
        return "GitHub 登录已失效：请点「退出 GitHub 登录」后再重新登录。"
    if any(k in low for k in ("could not resolve", "no such host", "timeout", "timed out", "connection", "dial tcp", "eof")):
        return (
            f"网络不通，提交失败：{raw[:200]}"
            "（登录与提交 issue 必须能访问 GitHub：请开启可用的 VPN/代理，或稍后重试；"
            "免 VPN 的公共镜像只用于检查更新和下载，不能代替带账号凭据的提交。）"
        )
    if raw:
        return f"提交失败：{raw[:300]}"
    return "提交失败（没有拿到 GitHub 的回复）"


def parse_device_code(text: str) -> str:
    """从 gh 输出里取一次性验证码（形如 ``ABCD-1234``），取不到返回空。

    实测 gh 2.100 的提示是 ``! One-time code (D732-A69C) copied to clipboard``。
    """
    for pattern in (r"one-time code[:\s(]+([A-Z0-9]{4}-[A-Z0-9]{4})", r"code[:\s(]+([A-Z0-9]{4}-[A-Z0-9]{4})"):
        m = re.search(pattern, text or "", re.IGNORECASE)
        if m:
            return m.group(1).upper()
    m = re.search(r"\b([A-Z0-9]{4}-[A-Z0-9]{4})\b", text or "")
    return m.group(1).upper() if m else ""


def default_git_protocol() -> str:
    """让 gh 不碰用户的全局 git 设置：本机已配 ssh 时仍用 https，避免登录流程顺手改全局配置。"""
    try:
        proc = _run_capture(["git", "config", "--global", "--get", "url.https://github.com/.insteadof"], timeout=10)
        if "git@github.com" in (proc.stdout or "") and os.name == "nt":
            return "ssh"
    except Exception:  # noqa: BLE001
        pass
    return "https"


# --------------------------------------------------------------------------- 下载 gh
@dataclass
class GhRelease:
    version: str = ""
    asset_name: str = ""
    asset_url: str = ""
    sha256: str = ""
    size: int = 0


def _asset_sha256(asset: dict) -> str:
    """GitHub 资产 ``digest``（``sha256:<64 hex>``）。"""
    digest = str(asset.get("digest") or "")
    if digest.lower().startswith("sha256:"):
        return digest.split(":", 1)[1].strip().lower()
    return ""


def pick_gh_asset(assets: list[dict], system: str = "", machine: str = "") -> Optional[dict]:
    """在 release 资产里挑当前平台的 zip。"""
    system = (system or sys.platform).lower()
    machine = (machine or platform.machine()).lower()
    if system.startswith("win"):
        want = "windows_amd64.zip" if machine in ("amd64", "x86_64") else "windows_arm64.zip"
    elif system == "darwin":
        want = "macOS_arm64.zip" if machine in ("arm64", "aarch64") else "macOS_amd64.zip"
    else:
        want = "linux_amd64.tar.gz" if machine in ("amd64", "x86_64") else "linux_arm64.tar.gz"
    for a in assets or []:
        name = str(a.get("name") or "")
        if name.endswith(want):
            return a
    return None


def fetch_gh_release(session=None, timeout: float = 20.0) -> GhRelease:
    """查 GitHub CLI 最新 release（匿名即可，不消耗用户额度）。

    r31：直连 api.github.com 失败（超时/连接错误/非 200）时，依次尝试公共只读镜像通道
    （``前缀 + https://api.github.com/...``）。只发匿名 GET，不带任何用户令牌。
    """
    import requests

    from videocaptioner.core import github_channels as ghch

    own = session is None
    sess = session or requests.Session()
    direct_url = f"{GITHUB_API}/repos/{GH_CLI_REPO}/releases/latest"
    candidates = [("GitHub 直连", direct_url)]
    if ghch.is_official_api_url(direct_url):
        candidates += [(m.name, ghch.mirror_url(m.prefix, direct_url)) for m in ghch.api_mirrors()]
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "VideoCaptioner-feedback"}
    errors: list = []
    last_exc: Optional[Exception] = None
    last_message = ""
    try:
        for idx, (label, url) in enumerate(candidates):
            resp = None
            try:
                resp = sess.get(url, headers=headers, timeout=timeout)
                status = int(getattr(resp, "status_code", 0) or 0)
                if status != 200:
                    last_exc = None
                    last_message = f"查询 GitHub CLI 版本失败（HTTP {status}）"
                    errors.append(f"{label}: {last_message}")
                    logger.warning("通过 %s 查询 GitHub CLI 版本失败：HTTP %s", label, status)
                    continue
                data = resp.json()
                asset = pick_gh_asset(list(data.get("assets") or []))
                if asset is None:
                    last_exc = None
                    last_message = "GitHub CLI 没有适合本机系统的安装包"
                    errors.append(f"{label}: {last_message}")
                    continue
                if idx > 0:
                    logger.info("已通过公共镜像通道 %s 查询 GitHub CLI 版本：%s", label, data.get("tag_name"))
                return GhRelease(
                    version=str(data.get("tag_name") or "").lstrip("v"),
                    asset_name=str(asset.get("name") or ""),
                    asset_url=str(asset.get("browser_download_url") or ""),
                    sha256=_asset_sha256(asset),
                    size=int(asset.get("size") or 0),
                )
            except Exception as exc:  # noqa: BLE001 - 单通道失败继续下一个
                last_exc = exc
                last_message = f"查询 GitHub CLI 版本失败：{type(exc).__name__}: {exc}"
                errors.append(f"{label}: {type(exc).__name__}: {exc}")
                logger.warning("通过 %s 查询 GitHub CLI 版本失败：%s", label, exc)
            finally:
                if resp is not None:
                    try:
                        resp.close()
                    except Exception:  # noqa: BLE001
                        pass
        if len(candidates) <= 1:
            if last_exc is not None:
                raise last_exc
            raise RuntimeError(last_message or "查询 GitHub CLI 版本失败")
        raise RuntimeError(f"{last_message}；已尝试直连与公共镜像通道：" + "；".join(errors))
    finally:
        if own:
            sess.close()


def _sha256_bytes(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


def download_and_install_gh(
    *, session=None, timeout: float = 120.0, progress: Optional[Callable[[str], None]] = None,
    cancel: Optional[Callable[[], bool]] = None,
) -> str:
    """下载官方 gh 压缩包 → 校验 SHA-256 → 解出 gh 到 ``BIN_PATH/gh_cli``。返回 gh 路径。

    ``cancel`` 返回 True 时中止下载并抛 ``RuntimeError("已取消下载 GitHub CLI")``。
    """
    import requests

    from videocaptioner.core import github_channels as ghch

    report = progress or (lambda _msg: None)
    should_cancel = cancel or (lambda: False)
    own = session is None
    sess = session or requests.Session()
    try:
        report("正在查询 GitHub CLI 版本…")
        info = fetch_gh_release(session=sess)
        if not info.asset_url:
            raise RuntimeError("GitHub CLI 下载地址为空")
        report(f"正在下载 GitHub CLI {info.version}…")
        # r31：先直连 GitHub 官方下载地址；网络不通/非 200 时回退公共只读镜像（匿名下载，不带 token）。
        download_urls = [("GitHub 直连", info.asset_url)]
        if ghch.is_official_release_asset_url(info.asset_url):
            download_urls += [(m.name, ghch.mirror_url(m.prefix, info.asset_url)) for m in ghch.download_mirrors()]
        data: Optional[bytes] = None
        errors: list = []
        last_exc: Optional[Exception] = None
        last_message = ""
        for idx, (label, url) in enumerate(download_urls):
            if should_cancel():
                raise RuntimeError("已取消下载 GitHub CLI")
            if idx > 0:
                report(f"GitHub 直连下载失败，改用公共镜像通道 {label} 下载 GitHub CLI {info.version}…")
            resp = None
            try:
                resp = sess.get(url, timeout=timeout, headers={"User-Agent": "VideoCaptioner-feedback"}, stream=True)
                status = int(getattr(resp, "status_code", 0) or 0)
                if status != 200:
                    last_exc = None
                    last_message = f"下载 GitHub CLI 失败（HTTP {status}）"
                    errors.append(f"{label}: {last_message}")
                    logger.warning("通过 %s 下载 GitHub CLI 失败：HTTP %s", label, status)
                    continue
                buf = bytearray()
                total = int(info.size or 0)
                last_pct = -1
                for chunk in resp.iter_content(chunk_size=64 * 1024):
                    if should_cancel():
                        raise RuntimeError("已取消下载 GitHub CLI")
                    if not chunk:
                        continue
                    buf.extend(chunk)
                    if total:
                        pct = int(len(buf) * 100 / total)
                        if pct >= last_pct + 10:
                            last_pct = pct
                            report(f"正在下载 GitHub CLI {info.version}… {pct}%")
                data = bytes(buf)
                if idx > 0:
                    logger.info("已通过公共镜像通道 %s 下载 GitHub CLI %s", label, info.version)
                break
            except RuntimeError:
                raise
            except Exception as exc:  # noqa: BLE001 - 网络异常：换下一个通道
                last_exc = exc
                last_message = f"下载 GitHub CLI 失败：{type(exc).__name__}: {exc}"
                errors.append(f"{label}: {type(exc).__name__}: {exc}")
                logger.warning("通过 %s 下载 GitHub CLI 失败：%s", label, exc)
            finally:
                if resp is not None:
                    try:
                        resp.close()
                    except Exception:  # noqa: BLE001
                        pass
        if data is None:
            if len(download_urls) <= 1:
                if last_exc is not None:
                    raise RuntimeError(f"下载 GitHub CLI 失败：{last_exc}") from last_exc
                raise RuntimeError(last_message or "下载 GitHub CLI 失败")
            raise RuntimeError(f"{last_message}；已尝试直连与公共镜像通道：" + "；".join(errors))
        if should_cancel():
            raise RuntimeError("已取消下载 GitHub CLI")
        if info.sha256:
            if _sha256_bytes(data) != info.sha256:
                raise RuntimeError("GitHub CLI 安装包校验失败（SHA-256 不匹配），已放弃安装")
        else:
            logger.warning("GitHub CLI 资产没有 digest，跳过校验")
        report("正在解压…")
        dest = our_gh_dir()
        dest.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            # 官方 Windows zip 是二层的 bin/gh.exe；macOS/Linux 是 bin/gh（也兼容带一层版本目录的打包）
            member = next(
                (n for n in zf.namelist() if n.lower().endswith(("bin/gh.exe", "bin/gh")) and not n.endswith("/")),
                None,
            )
            if member is None:
                raise RuntimeError("GitHub CLI 压缩包里没找到 gh 可执行文件")
            target = our_gh_path()
            tmp = target.with_suffix(".tmp")
            with zf.open(member) as src, open(tmp, "wb") as out:
                shutil.copyfileobj(src, out)
            os.replace(tmp, target)
        report(f"GitHub CLI {info.version} 已就绪")
        return str(our_gh_path())
    finally:
        if own:
            sess.close()


def repo_issues_note(gh_path: Optional[str] = None, owner_repo: str = "") -> str:
    """预检仓库是否开着 Issues；开着或查不到返回空串，关闭时返回给用户看的说明。

    只对「确认已关闭」返回非空；查不到（没装 gh / 断网）不拦着用户。
    """
    repo = owner_repo or _default_owner_repo()
    path = gh_path
    if not path:
        return ""
    try:
        proc = _run_capture(
            [path, "repo", "view", repo, "--json", "hasIssuesEnabled", "-q", ".hasIssuesEnabled"], timeout=20
        )
    except Exception:  # noqa: BLE001
        return ""
    out = ((proc.stdout or "") + (proc.stderr or "")).strip().lower()
    if proc.returncode == 0 and out.startswith("false"):
        return (
            f"当前仓库 {repo} 的 Issues 功能处于关闭状态，提交会失败；"
            "需要仓库维护者在 GitHub 仓库 Settings → Features 里勾选 Issues 后才能收到反馈。"
        )
    return ""


# --------------------------------------------------------------------------- 发 issue
@dataclass
class IssueResult:
    ok: bool = False
    number: int = 0
    url: str = ""
    message: str = ""


def build_issue_body(body: str, extra: str = "") -> str:
    body = (body or "").strip()
    extra = (extra or "").strip()
    if not extra:
        return body
    return f"{body}\n\n---\n{extra}" if body else extra


def environment_line(app_version: str = "") -> str:
    """自动附带的版本与系统信息（用户可在正文里删掉）。"""
    try:
        from PyQt5.QtCore import QT_VERSION_STR

        qt = f" / Qt {QT_VERSION_STR}"
    except Exception:  # noqa: BLE001
        qt = ""
    ver = app_version
    if not ver:
        try:
            from videocaptioner.config import VERSION

            ver = VERSION
        except Exception:  # noqa: BLE001
            ver = "?"
    os_name = f"{platform.system()} {platform.release()} ({platform.version()})"
    return f"版本：{ver}{qt}\n系统：{os_name}\n架构：{platform.machine()}"


__all__ = [
    "AuthState",
    "GhRelease",
    "IssueResult",
    "MODE_ASK",
    "MODE_BROWSER",
    "MODE_GITHUB",
    "_run_capture",
    "active_login",
    "build_issue_body",
    "check_auth",
    "create_issue_via_gh",
    "default_git_protocol",
    "download_and_install_gh",
    "environment_line",
    "explain_gh_error",
    "fetch_gh_release",
    "find_gh",
    "get_mode",
    "get_token",
    "gh_candidates",
    "gh_config_dir",
    "gh_version",
    "invalidate_auth_cache",
    "load_state",
    "login_already_done",
    "login_succeeded",
    "logout",
    "our_gh_path",
    "parse_device_code",
    "parse_gh_auth_output",
    "parse_hosts_active_login",
    "parse_login_from_output",
    "pick_gh_asset",
    "remember_logged_in",
    "repo_issues_note",
    "set_mode",
    "start_login_web",
    "state_path",
]
