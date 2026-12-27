"""软件内「提供反馈」核心逻辑：用官方 GitHub CLI（gh）登录并在仓库里创建 issue。

工作方式
--------
* **登录**：软件调用 ``gh auth login --web``（OAuth 设备码）。用户只在自己的浏览器里确认授权，
  软件看不到、也不保存 GitHub 密码；成功后令牌由 gh 自己存进本机凭据存储（Windows 为凭据管理器），
  之后 ``gh auth status`` 可确认已登录账号、``gh auth logout`` 可退出。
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


def gh_version(gh_path: str) -> str:
    """``gh version 2.100.0 (2026-….)`` → ``2.100.0``；取不到返回空。"""
    try:
        proc = subprocess.run(
            [gh_path, "--version"], capture_output=True, text=True, timeout=20, creationflags=_no_window()
        )
    except Exception:  # noqa: BLE001
        return ""
    m = re.search(r"gh version\s+v?([0-9][0-9.]*)", (proc.stdout or "") + (proc.stderr or ""))
    return m.group(1) if m else ""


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


def check_auth(gh_path: Optional[str] = None) -> AuthState:
    path = gh_path or find_gh()
    if not path:
        return AuthState(installed=False)
    version = gh_version(path)
    try:
        proc = subprocess.run(
            [path, "auth", "status"], capture_output=True, text=True, timeout=30,
            env=_env_without_gh_token(), creationflags=_no_window(),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("gh auth status 失败：%s", exc)
        return AuthState(installed=True, version=version, gh_path=path, error=str(exc))
    text = (proc.stdout or "") + (proc.stderr or "")
    logged, login = parse_gh_auth_output(text)
    return AuthState(installed=True, logged_in=logged, login=login, version=version, gh_path=path)


def get_token(gh_path: Optional[str] = None) -> str:
    """取当前 gh 登录的令牌（只在本机临时用于调用 API，不落盘、不记日志）。"""
    path = gh_path or find_gh()
    if not path:
        return ""
    try:
        proc = subprocess.run(
            [path, "auth", "token"], capture_output=True, text=True, timeout=30,
            env=_env_without_gh_token(), creationflags=_no_window(),
        )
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
        proc = subprocess.run(
            cmd, capture_output=True, text=True, input="\n", timeout=30,
            env=_env_without_gh_token(), creationflags=_no_window(),
        )
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"
    ok = proc.returncode == 0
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
            proc = subprocess.run(
                [gh_path, "issue", "create", "-R", repo, "-t", title, "-F", path],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=timeout, env=_env_without_gh_token(), creationflags=_no_window(),
            )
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
        return f"网络不通，提交失败：{raw[:200]}"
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
        proc = subprocess.run(
            ["git", "config", "--global", "--get", "url.https://github.com/.insteadof"],
            capture_output=True, text=True, timeout=10, creationflags=_no_window(),
        )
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
    """查 GitHub CLI 最新 release（匿名即可，不消耗用户额度）。"""
    import requests

    own = session is None
    sess = session or requests.Session()
    try:
        resp = sess.get(
            f"{GITHUB_API}/repos/{GH_CLI_REPO}/releases/latest",
            headers={"Accept": "application/vnd.github+json", "User-Agent": "VideoCaptioner-feedback"},
            timeout=timeout,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"查询 GitHub CLI 版本失败（HTTP {resp.status_code}）")
        data = resp.json()
        asset = pick_gh_asset(list(data.get("assets") or []))
        if asset is None:
            raise RuntimeError("GitHub CLI 没有适合本机系统的安装包")
        return GhRelease(
            version=str(data.get("tag_name") or "").lstrip("v"),
            asset_name=str(asset.get("name") or ""),
            asset_url=str(asset.get("browser_download_url") or ""),
            sha256=_asset_sha256(asset),
            size=int(asset.get("size") or 0),
        )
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
        resp = sess.get(
            info.asset_url, timeout=timeout, headers={"User-Agent": "VideoCaptioner-feedback"}, stream=True
        )
        try:
            if resp.status_code != 200:
                raise RuntimeError(f"下载 GitHub CLI 失败（HTTP {resp.status_code}）")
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
        finally:
            resp.close()
        data = bytes(buf)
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
        proc = subprocess.run(
            [path, "repo", "view", repo, "--json", "hasIssuesEnabled", "-q", ".hasIssuesEnabled"],
            capture_output=True, text=True, timeout=25, env=_env_without_gh_token(), creationflags=_no_window(),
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
    "gh_version",
    "load_state",
    "login_already_done",
    "login_succeeded",
    "logout",
    "our_gh_path",
    "parse_device_code",
    "parse_gh_auth_output",
    "pick_gh_asset",
    "repo_issues_note",
    "set_mode",
    "start_login_web",
    "state_path",
]
