"""r7：真正的自动更新（GitHub Releases）。

旧行为：设置页「检查更新」只是用浏览器打开 fork 的 Releases 网页。
现在：请求 GitHub API 的 latest release → 比较版本 → 下载 Windows 安装包（Setup.exe，
其次便携 zip）→ 校验 sha256（release 正文里带 ``sha256: <hex>`` 时）→ 静默安装并重启。

部署形态与策略
* **onedir 安装版（Inno Setup，安装到 %LOCALAPPDATA%\\Programs\\VideoCaptioner）**：
  下载 ``VideoCaptioner-Setup-win64-<ver>.exe`` 后以 ``/SILENT /CLOSEAPPLICATIONS /NORESTART /SP-``
  启动安装器；安装器会关闭正在运行的旧程序并覆盖为新版本，结束后自动启动新版本。
* **便携 zip**（Setup.exe 不存在时）：解压覆盖当前程序目录，再启动新的 exe。
* **源码 checkout（开发态）**：``git fetch`` + ``git merge --ff-only origin/master``。

安全：下载必须 >= 1MB 且不是 HTML（防代理/登录页误当安装包）；sha256 不匹配直接拒绝。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from videocaptioner.core.utils.logger import setup_logger

logger = setup_logger("updater")

# 模块级别名：测试可 monkeypatch ``updater.urlopen`` 做离线验证
urlopen = urllib.request.urlopen

OWNER_REPO = "killServer0/VideoCaptioner"
RELEASES_API = f"https://api.github.com/repos/{OWNER_REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{OWNER_REPO}/releases"
USER_AGENT = "VideoCaptioner-Updater"
MIN_ASSET_BYTES = 1024 * 1024  # 1 MB：比这个小的一定不是安装包

_HEX64 = re.compile(r"\b[0-9a-fA-F]{64}\b")
_VERSION_CORE = re.compile(r"(\d+(?:\.\d+)*)(?:[-_.]?r(\d+))?", re.IGNORECASE)


@dataclass(frozen=True)
class UpdateInfo:
    version: str
    notes: str
    page_url: str
    asset_name: str
    asset_url: str
    asset_size: int = 0
    sha256: str = ""
    published_at: str = ""
    assets: List[dict] = field(default_factory=list, compare=False, repr=False)


# ------------------------------------------------------------------ version


def parse_version(text: str) -> Tuple[int, ...]:
    """把 '1.4.2-r7' / 'v1.4.2' / '1.4.2-r10' 解析为可比较元组。

    规则：主版本按点分段成数字；若有 -rN 后缀，把 N 作为额外分量附在后面；
    这样 1.4.2-r10 > 1.4.2-r7，且 1.4.3 > 1.4.2-r99。
    无法识别时返回 (0,)。
    """
    if not isinstance(text, str):
        return (0,)
    s = text.strip().lstrip("vV").strip()
    m = _VERSION_CORE.search(s)
    if not m:
        return (0,)
    try:
        core = [int(x) for x in m.group(1).split(".")]
    except ValueError:
        return (0,)
    if m.group(2):
        core.append(int(m.group(2)))
    else:
        # 没有 -rN：pad 一个 0，使其不高于同主版本带 rN 的构建
        core.append(0)
    # 去掉尾部 0 以免长度差异影响比较？元组比较按位进行，长度不同时较短者小；
    # 把主版本规范为至少 3 段再加后缀段，保证 1.4 == 1.4.0
    while len(core) < 4:
        core.append(0)
    return tuple(core)


def is_newer(latest: str, current: str) -> bool:
    """latest 是否比 current 新。无法解析时返回 False。"""
    try:
        lv = parse_version(latest)
        cv = parse_version(current)
        if lv == (0,) or cv == (0,):
            return False
        return lv > cv
    except Exception:  # noqa: BLE001
        return False


# ------------------------------------------------------------------ release parsing


def pick_asset(assets: List[dict]) -> Optional[dict]:
    """在 release assets 里挑 Windows 安装包：Setup.exe 优先，其次便携 zip。"""
    if not assets:
        return None
    setup = None
    portable = None
    for a in assets:
        if not isinstance(a, dict):
            continue
        name = str(a.get("name") or "")
        low = name.lower()
        if not low.endswith((".exe", ".zip")):
            continue
        if low.startswith("videocaptioner-setup-win64-") and low.endswith(".exe"):
            setup = a
        elif low.startswith("videocaptioner-") and "windows-x64" in low and low.endswith(".zip"):
            portable = a
    return setup or portable


def parse_sha256(text: str, filename: str = "") -> str:
    """从 release 正文里找 sha256。

    支持：``sha256: <hex>``、``sha256=<hex>``、``SHA256 (<file>) = <hex>``、
    以及 ``<hex>  <file>`` 的 SHA256SUMS 行。找到返回 64 位小写 hex，否则空串。
    """
    if not text:
        return ""
    for m in re.finditer(r"sha256[\s:=(]*([0-9a-fA-F]{64})", text, re.IGNORECASE):
        return m.group(1).lower()
    lines = text.splitlines()
    if filename:
        fname = filename.lower()
        for line in lines:
            low = line.lower()
            if fname in low:
                m = _HEX64.search(line)
                if m:
                    return m.group(0).lower()
    for line in lines:
        if "sha256sums" in line.lower():
            m = _HEX64.search(line)
            if m:
                return m.group(0).lower()
    return ""


def _http_get_json(url: str, timeout: float) -> dict:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/vnd.github+json",
        },
    )
    with urlopen(req, timeout=timeout) as resp:  # type: ignore[attr-defined]
        raw = resp.read()
    data = json.loads(raw.decode("utf-8", errors="replace"))
    if not isinstance(data, dict):
        raise ValueError("release 响应不是 JSON 对象")
    return data


def fetch_latest_update(current_version: str, timeout: float = 10.0) -> Tuple[Optional[UpdateInfo], str]:
    """请求 GitHub 最新 release 并判断是否需要更新。

    返回 ``(info, message)``：
    * 有更新：info 为 UpdateInfo，message 为 ""；
    * 已是最新：info None，message 为 "已是最新版本（...）"；
    * 请求失败/没有可用产物：info None，message 是中文原因（不抛异常）。
    """
    try:
        data = _http_get_json(RELEASES_API, timeout)
    except urllib.error.HTTPError as e:
        if e.code == 403:
            return None, "GitHub 接口访问受限（403，可能触发了限流），请稍后再试或手动打开 Releases 页面。"
        return None, f"检查更新失败：GitHub 返回 HTTP {e.code}"
    except urllib.error.URLError as e:
        return None, f"检查更新失败：无法连接 GitHub（{getattr(e, 'reason', e)}）"
    except Exception as e:  # noqa: BLE001
        return None, f"检查更新失败：{e}"

    tag = str(data.get("tag_name") or data.get("name") or "").strip()
    if not tag:
        return None, "检查更新失败：最新 release 没有 tag_name"
    version = tag.lstrip("vV")
    current = str(current_version or "").lstrip("vV")
    if not is_newer(version, current):
        return None, f"已是最新版本（{current}）"

    notes = str(data.get("body") or "")
    if len(notes) > 8000:
        notes = notes[:8000] + "\n…（更新说明过长已截断）"
    assets = data.get("assets") if isinstance(data.get("assets"), list) else []
    asset = pick_asset(assets)
    if not asset:
        return None, f"发现新版本 {version}，但该 Release 没有可用的 Windows 安装包；请到 {RELEASES_PAGE} 手动下载。"
    info = UpdateInfo(
        version=version,
        notes=notes,
        page_url=str(data.get("html_url") or RELEASES_PAGE),
        asset_name=str(asset.get("name") or ""),
        asset_url=str(asset.get("browser_download_url") or ""),
        asset_size=int(asset.get("size") or 0),
        sha256=parse_sha256(notes, str(asset.get("name") or "")),
        published_at=str(data.get("published_at") or ""),
        assets=assets,
    )
    return info, ""


# ------------------------------------------------------------------ install strategy


def can_update_in_place() -> bool:
    """是否属于可原地更新的形态：冻结 onedir 安装版，或源码 checkout（含 .git）。"""
    if getattr(sys, "frozen", False):
        return True
    try:
        return (Path(__file__).resolve().parents[3] / ".git").exists()
    except Exception:  # noqa: BLE001
        return False


def is_source_checkout() -> bool:
    return not getattr(sys, "frozen", False) and (current_install_dir() / ".git").exists()


def current_install_dir() -> Path:
    """冻结态：exe 所在目录；源码态：仓库根。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[3]


def sha256_of_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _discard_partial(path: Path) -> None:
    """下载失败/校验失败：把半成品改名成 .part 留在原地（不永久删除）。"""
    try:
        if path.exists():
            target = path.with_suffix(path.suffix + ".part")
            if target.exists():
                target = path.with_suffix(path.suffix + f".{os.getpid()}.part")
            os.replace(path, target)
            logger.info("已把不完整的下载文件改名为 %s", target)
    except Exception:  # noqa: BLE001
        logger.warning("无法重命名不完整下载文件：%s", path)


def download_update(
    info: UpdateInfo,
    dest_dir: Path,
    progress: Optional[Callable[[int, str], None]] = None,
    cancel: Optional[Callable[[], bool]] = None,
) -> Path:
    """流式下载安装包到 dest_dir/info.asset_name；每 1% 回报一次进度。

    * 文件 < 1MB 或内容看起来是 HTML → ValueError；
    * info.sha256 非空且不匹配 → ValueError（半成品改名为 .part，不留在原路径）；
    * cancel() 返回 True → RuntimeError("已取消")。
    """
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / info.asset_name
    if not info.asset_url:
        raise ValueError("没有下载地址（asset_url 为空）")
    req = urllib.request.Request(
        info.asset_url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/octet-stream"},
    )
    last_percent = -1
    total = 0
    try:
        with urlopen(req, timeout=30) as resp:  # type: ignore[attr-defined]
            headers = getattr(resp, "headers", None)
            length = 0
            if headers is not None:
                try:
                    length = int(headers.get("Content-Length") or 0)
                except Exception:  # noqa: BLE001
                    length = 0
            if length <= 0:
                length = int(info.asset_size or 0)
            with open(dest, "wb") as f:
                first = True
                while True:
                    if cancel is not None and cancel():
                        raise RuntimeError("已取消")
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    if first:
                        first = False
                        head = chunk[:512].lstrip().lower()
                        if head.startswith(b"<html") or b"<html" in head or head.startswith(b"<!doctype html"):
                            raise ValueError("下载到的内容是 HTML 页面而不是安装包（可能需要代理/登录）")
                    f.write(chunk)
                    total += len(chunk)
                    if progress is not None:
                        if length > 0:
                            percent = min(100, int(total * 100 / length))
                        else:
                            percent = min(99, int(total / max(MIN_ASSET_BYTES, 1)))
                        if percent != last_percent:
                            last_percent = percent
                            progress(percent, f"正在下载 {info.asset_name}（{percent}%）")
        if total < MIN_ASSET_BYTES:
            raise ValueError(f"下载的文件太小（{total} 字节），不像安装包")
        if info.sha256:
            actual = sha256_of_file(dest)
            if actual.lower() != info.sha256.lower():
                raise ValueError(f"安装包校验失败（sha256 不一致：期望 {info.sha256[:12]}…，实际 {actual[:12]}…）")
        if progress is not None:
            progress(100, f"下载完成：{info.asset_name}")
        return dest
    except Exception:
        _discard_partial(dest)
        raise


def _detach_kwargs() -> dict:
    kwargs: dict = {"stdin": subprocess.DEVNULL}
    if os.name == "nt":
        kwargs["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        )
    return kwargs


def install_installer(installer_path: Path) -> List[str]:
    """启动 Inno Setup 静默安装（原地覆盖升级）并返回 argv。

    /SILENT 只显示进度不提问；/CLOSEAPPLICATIONS 关闭占用文件的程序；
    /NORESTART 不自动重启系统；/SP- 跳过「准备安装」提示。
    """
    installer_path = Path(installer_path)
    argv = [str(installer_path), "/SILENT", "/CLOSEAPPLICATIONS", "/NORESTART", "/SP-"]
    subprocess.Popen(argv, **_detach_kwargs())  # noqa: S603 - 启动的是刚校验过的官方安装包
    return argv


def install_portable_zip(zip_path: Path, target_dir: Path, app_exe: str, wait_pid: int) -> Path:
    """生成并启动升级脚本：等待当前进程退出 → 解压覆盖 → 重新启动 exe。返回脚本路径。"""
    zip_path = Path(zip_path)
    target_dir = Path(target_dir)
    app_exe = str(app_exe)
    script = Path(tempfile.gettempdir()) / f"VideoCaptioner_update_{os.getpid()}.bat"
    ps_zip = str(zip_path).replace("'", "''")
    ps_dir = str(target_dir).replace("'", "''")
    script.write_text(
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        ":wait\r\n"
        f'tasklist /FI "PID eq {int(wait_pid)}" 2>nul | find "{int(wait_pid)}" >nul\r\n'
        "if not errorlevel 1 (\r\n"
        "  ping -n 2 127.0.0.1 >nul\r\n"
        "  goto wait\r\n"
        ")\r\n"
        "timeout /t 1 /nobreak >nul\r\n"
        "powershell -NoProfile -ExecutionPolicy Bypass -Command "
        f"\"Expand-Archive -LiteralPath '{ps_zip}' -DestinationPath '{ps_dir}' -Force\"\r\n"
        f'start "" "{app_exe}"\r\n',
        encoding="utf-8",
    )
    subprocess.Popen(["cmd.exe", "/c", str(script)], **_detach_kwargs())  # noqa: S603
    return script


def _run_quiet(argv: List[str], timeout: float = 120.0) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)  # noqa: S603


def update_from_source(progress: Optional[Callable[[int, str], None]] = None) -> Tuple[bool, str]:
    """源码 checkout：git fetch + git merge --ff-only origin/master。"""
    root = current_install_dir()
    try:
        status = _run_quiet(["git", "-C", str(root), "status", "--porcelain"], timeout=30)
        if status.returncode != 0:
            return False, f"git 状态检查失败：{(status.stderr or '').strip()[:300]}"
        if status.stdout.strip():
            return False, "本机有未提交改动，已跳过 git 更新（请先提交或暂存）"
        if progress is not None:
            progress(20, "正在拉取 origin…")
        fetch = _run_quiet(["git", "-C", str(root), "fetch", "--all", "--prune"], timeout=300)
        if fetch.returncode != 0:
            return False, f"git fetch 失败：{(fetch.stderr or '').strip()[:400]}"
        if progress is not None:
            progress(70, "正在快进合并 origin/master…")
        merge = _run_quiet(["git", "-C", str(root), "merge", "--ff-only", "origin/master"], timeout=120)
        if merge.returncode != 0:
            return False, f"git merge 失败：{(merge.stderr or merge.stdout or '').strip()[:400]}"
        head = _run_quiet(["git", "-C", str(root), "rev-parse", "--short", "HEAD"], timeout=30)
        if progress is not None:
            progress(100, "源码已更新")
        return True, f"已更新到 {head.stdout.strip() or '最新 master'}"
    except Exception as e:  # noqa: BLE001
        return False, f"git 更新失败：{e}"


def release_download_dir() -> Path:
    from videocaptioner.config import APPDATA_PATH

    path = Path(APPDATA_PATH) / "updates"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _find_installed_exe() -> Optional[Path]:
    cand = current_install_dir() / "VideoCaptioner.exe"
    return cand if cand.exists() else None


__all__ = [
    "OWNER_REPO",
    "RELEASES_API",
    "RELEASES_PAGE",
    "UpdateInfo",
    "parse_version",
    "is_newer",
    "pick_asset",
    "parse_sha256",
    "fetch_latest_update",
    "can_update_in_place",
    "is_source_checkout",
    "current_install_dir",
    "sha256_of_file",
    "download_update",
    "install_installer",
    "install_portable_zip",
    "update_from_source",
    "release_download_dir",
    "shutil",
]
