"""自动更新（GitHub Releases）。r7 引入，r19 修正「下载完成后装不上 / 装完不回来」的几处断点。

请求 GitHub API 的 latest release → 比较版本（含 ``-rN`` 后缀的数值比较）→ 下载 Windows 安装包
（Setup.exe，其次便携 zip）→ 校验大小/HTML/sha256 → 由应用自己退出后交给后台助手安装并重启。

部署形态与策略（r19）
* **onedir 安装版（Inno Setup，安装到 %LOCALAPPDATA%\\Programs\\VideoCaptioner）**：
  安装器在静默模式下检测到 ``VideoCaptioner.exe`` / ``videocaptioner-cli.exe``（含看门狗）仍在运行会
  直接中止（``scripts/installer.iss`` 的 PrepareToInstall，r12 决策：静默安装绝不代杀进程），而且
  ``CloseApplications=no`` 让 ``/CLOSEAPPLICATIONS`` 不起作用、``[Run]`` 带 ``skipifsilent`` 静默装完
  也不会自动启动。所以 r19 改为：
    1. 下载校验完成后启动独立的 PowerShell 等待器 ``install_installer_after_exit``；
    2. ``UpdateDialog`` 成功后请求主窗口真正退出（停任务 → 写正常退出标记 → 关托盘/窗口 → quit），
       崩溃看门狗看到退出码 0 + clean_exit 自行退出；
    3. 等待器等旧 PID 与 ``VideoCaptioner.exe`` / ``videocaptioner-cli.exe`` 全部退出后，以
       ``/SILENT /CLOSEAPPLICATIONS /NORESTART /SP-`` 运行安装器；退出码 0 → 启动新版本，
       否则重新打开现有版本并把原因写进 ``%TEMP%\\VideoCaptioner_update_install.log``。
  ``install_installer``（r7 的直接启动接口）保留给兼容/单元测试，不再被自动更新使用。
* **便携 zip**（Release 里没有 Setup.exe 时）：后台批处理等旧进程退出后，把 zip 解压到临时目录，
  再把压缩包顶层 ``VideoCaptioner\\`` 里的**内容**复制覆盖到程序目录（修正 r18 及以前直接解压到
  程序目录导致多出一层 ``VideoCaptioner\\``、旧 exe 未被覆盖的问题），必要时等看门狗退出，最后重启新 exe。
* **源码 checkout（开发态）**：``git fetch`` + ``git merge --ff-only origin/master``（无需退出）。

安全：下载必须 >= 1MB 且不是 HTML（防代理/登录页误当安装包）；sha256 不匹配直接拒绝。
说明：安装包未做代码签名，Windows SmartScreen 可能对首次运行给出提示。
r21：GitHub API 未认证按 IP 限流（约 60 次/小时，共享出口 IP 上可能更早用尽）。API 返回 403/429/5xx
或连接失败时，``fetch_latest_update`` 自动改用不依赖 api.github.com 的备用通道：GitHub Releases
网页（``releases.atom`` 取版本与说明、``releases/latest`` 取最新 tag、``expanded_assets/<tag>`` 取
资产列表与 sha256 digest）。下载地址与 sha256 校验规则保持不变；两条通道都失败时才报错。
r31：直连 API 与直连 Releases 网页都失败时（例如没开 VPN / 代理节点失效），再自动回退到公共只读镜像通道
（``core.github_channels``：gh-proxy.com / gh-proxy.org 读 API，gh-proxy.com / gh-proxy.org / ghproxy.net
下载安装包）。镜像返回的 release 指纹（tag + 资产名 + 大小 + sha256 digest）至少两个一致才直接采信；只有
一个可用时记录警告后使用。下载仍是同样的 sha256 校验，校验失败（内容被篡改/损坏）不会静默换源。
"""

from __future__ import annotations

import hashlib
import html as html_lib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from videocaptioner.core import github_channels
from videocaptioner.core.utils.logger import setup_logger

logger = setup_logger("updater")

# 模块级别名：测试可 monkeypatch ``updater.urlopen`` 做离线验证
urlopen = urllib.request.urlopen

OWNER_REPO = "killServer0/VideoCaptioner"
RELEASES_API = f"https://api.github.com/repos/{OWNER_REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{OWNER_REPO}/releases"
RELEASES_ATOM = f"https://github.com/{OWNER_REPO}/releases.atom"
RELEASES_LATEST_PAGE = f"https://github.com/{OWNER_REPO}/releases/latest"
RELEASES_EXPANDED_ASSETS = f"https://github.com/{OWNER_REPO}/releases/expanded_assets/"
USER_AGENT = "VideoCaptioner-Updater"
MIN_ASSET_BYTES = 1024 * 1024  # 1 MB：比这个小的一定不是安装包

# r23：下载加速 / 抗抖动参数（均为模块级常量，测试可 monkeypatch 调小）
DOWNLOAD_SEGMENT_BYTES = 8 * 1024 * 1024  # 每个 Range 分片 8 MB
DOWNLOAD_CONNECTIONS = 4  # 同时 4 条连接（实测比单连接快约 3–4 倍；再多收益递减且易被 CDN 限速）
DOWNLOAD_MIN_PARALLEL_BYTES = 4 * 1024 * 1024  # 小于 4 MB 的文件直接单连接
DOWNLOAD_MAX_ATTEMPTS = 4  # 每个分片最多尝试 4 次（首次 + 3 次重试）
DOWNLOAD_RETRY_BACKOFF = 0.4  # 秒；第 n 次失败后等 n * backoff
DOWNLOAD_READ_TIMEOUT = 20.0  # 秒；单次 socket 读/连接的静默超时，超过即视为连接卡死并重连续传

_HEX64 = re.compile(r"\b[0-9a-fA-F]{64}\b")
_VERSION_CORE = re.compile(r"(\d+(?:\.\d+)*)(?:[-_.]?r(\d+))?", re.IGNORECASE)

# r19：本进程启动过的更新助手（安装等待器 / 便携解压脚本）PID；主窗口退出清理子进程时必须跳过它们，
# 否则会在 atexit 的 MainWindow.stop() 里把刚要等旧进程退出的助手一起杀掉，更新永远装不上。
_UPDATE_HELPER_PIDS: set = set()

# r22：此刻本进程是否有一段下载在进行（供主窗口/更新框判断「关闭会不会打断下载」）。
# download_update 进入时置位、结束时复位（finally）；不参与任何联网/安装逻辑。
_DOWNLOADING_COUNT = 0


def is_downloading_update() -> bool:
    """是否有更新包正在下载（r22）。"""
    return _DOWNLOADING_COUNT > 0


def update_helper_pids() -> set:
    """当前进程启动过的更新助手 PID 集合（供退出清理跳过）。"""
    return set(_UPDATE_HELPER_PIDS)


def _remember_helper_pid(proc) -> None:
    try:
        pid = int(getattr(proc, "pid", 0) or 0)
    except Exception:  # noqa: BLE001
        pid = 0
    if pid > 0:
        _UPDATE_HELPER_PIDS.add(pid)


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


def _sha256_from_asset(asset: dict) -> str:
    """r19：GitHub Release 资产自带的 ``digest`` 字段（形如 ``sha256:<64 hex>``，2025 起可用）。"""
    try:
        raw = str(asset.get("digest") or "").strip()
    except Exception:  # noqa: BLE001
        return ""
    if raw.lower().startswith("sha256:"):
        value = raw.split(":", 1)[1].strip().lower()
        if _HEX64.fullmatch(value):
            return value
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


def _http_get_text(url: str, timeout: float) -> Tuple[str, str]:
    """GET 一个网页/feed，返回 ``(最终 URL, 文本)``（跟随重定向）。"""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/atom+xml;q=0.9,*/*;q=0.8",
        },
    )
    with urlopen(req, timeout=timeout) as resp:  # type: ignore[attr-defined]
        raw = resp.read()
        final_url = url
        try:
            got = resp.geturl()
            if got:
                final_url = str(got)
        except Exception:  # noqa: BLE001
            pass
    return final_url, raw.decode("utf-8", errors="replace")


def _parse_human_size(text: str) -> int:
    """把 GitHub 资产列表里的 ``212 MB`` 这类显示值换算成字节数（近似值，仅用于展示/进度兜底）。"""
    m = re.match(r"^\s*([\d.,]+)\s*(TB|GB|MB|KB|Bytes|B)\s*$", str(text or ""), re.IGNORECASE)
    if not m:
        return 0
    try:
        number = float(m.group(1).replace(",", ""))
    except ValueError:
        return 0
    unit = m.group(2).upper()
    factor = {"B": 1, "BYTES": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4}[unit]
    return int(number * factor)


def _html_to_text(fragment: str) -> str:
    """把 Release 说明的 HTML 片段转成 UpdateDialog 可读的纯文本。"""
    if not fragment:
        return ""
    s = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", "", fragment)
    s = re.sub(r"(?i)<br\s*/?>", "\n", s)
    s = re.sub(r"(?i)<li[^>]*>", "\n• ", s)
    s = re.sub(r"(?i)<hr\s*/?>", "\n", s)
    s = re.sub(r"(?i)</t[dh]>", "  ", s)
    s = re.sub(r"(?i)</(p|div|h[1-6]|li|tr|ul|ol|table|thead|tbody|blockquote|pre)>", "\n", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = html_lib.unescape(s).replace("\xa0", " ")
    s = re.sub(r"[ \t]+\n", "\n", s)
    s = re.sub(r"\n[ \t]+", "\n", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def _parse_atom_entries(atom_text: str) -> List[dict]:
    """解析 GitHub releases.atom：返回 ``[{tag,title,notes,published,url}, ...]``（保持 feed 顺序）。"""
    entries: List[dict] = []
    for m in re.finditer(r"<entry>(.*?)</entry>", str(atom_text or ""), re.DOTALL):
        e = m.group(1)
        link = re.search(r'<link[^>]*href="([^"]+)"', e)
        url = html_lib.unescape(link.group(1)).strip() if link else ""
        tm = re.search(r"/releases/tag/([^/?#]+)", url)
        if not tm:
            continue
        tag = urllib.parse.unquote(tm.group(1))

        def _tag_text(name: str) -> str:
            mm = re.search(rf"<{name}[^>]*>(.*?)</{name}>", e, re.DOTALL)
            return html_lib.unescape(mm.group(1)).strip() if mm else ""

        content = re.search(r'<content type="html">(.*?)</content>', e, re.DOTALL)
        body_html = html_lib.unescape(content.group(1)) if content else ""
        entries.append(
            {
                "tag": tag,
                "title": _tag_text("title"),
                "notes": _html_to_text(body_html),
                "published": _tag_text("updated") or _tag_text("published"),
                "url": url,
            }
        )
    return entries


def _parse_expanded_assets_html(page: str) -> List[dict]:
    """解析 ``/<owner>/<repo>/releases/expanded_assets/<tag>`` 的资产行。

    每行形如 ``<li class="Box-row ..."><a href="/OWNER/REPO/releases/download/TAG/NAME">NAME</a> ...
    sha256:<hex> ... 212 MB``。只接受指向本仓库 ``/releases/download/`` 的链接（跳过 Source code 行）。
    """
    assets: List[dict] = []
    rows = re.findall(r'<li[^>]*class="Box-row[^"]*"[^>]*>(.*?)</li>', str(page or ""), re.DOTALL)
    for row in rows:
        href = re.search(r'<a[^>]*href="([^"]*/releases/download/[^"]+)"', row)
        if not href:
            continue
        raw_url = html_lib.unescape(href.group(1)).strip()
        if raw_url.startswith("/"):
            raw_url = "https://github.com" + raw_url
        parsed = urllib.parse.urlsplit(raw_url)
        if parsed.scheme != "https" or parsed.netloc != "github.com":
            continue
        if not parsed.path.startswith(f"/{OWNER_REPO}/releases/download/"):
            continue
        name_m = re.search(r'<span class="text-bold">([^<]+)</span>', row)
        name = html_lib.unescape(name_m.group(1)).strip() if name_m else ""
        if not name:
            name = urllib.parse.unquote(parsed.path.rsplit("/", 1)[-1])
        digest_m = re.search(r"sha256:([0-9a-fA-F]{64})\b", row)
        digest = f"sha256:{digest_m.group(1).lower()}" if digest_m else ""
        text = re.sub(r"(?is)<svg.*?</svg>", " ", row)
        text = html_lib.unescape(re.sub(r"<[^>]+>", " ", text))
        size_m = re.search(r"(\d[\d.,]*\s*(?:TB|GB|MB|KB|Bytes|B))\b", text, re.IGNORECASE)
        size = _parse_human_size(size_m.group(1)) if size_m else 0
        assets.append(
            {
                "name": name,
                "browser_download_url": raw_url,
                "size": size,
                "digest": digest,
                "content_type": "application/octet-stream",
                "state": "uploaded",
            }
        )
    return assets


def _fetch_release_via_web(timeout: float = 10.0) -> dict:
    """r21 备用通道：不访问 api.github.com，直接读 GitHub Releases 网页。

    * ``releases/latest``（302 → /releases/tag/<tag>）确定最新正式版 tag；失败时退回 atom 第一条；
    * ``releases.atom`` 提供更新说明（HTML → 纯文本）与发布时间；
    * ``releases/expanded_assets/<tag>`` 提供资产名、下载地址、大小与 sha256 digest。

    返回与 REST ``/releases/latest`` 同形的 dict（tag_name/body/html_url/published_at/assets），
    交给 ``fetch_latest_update`` 里同一套版本比较 / pick_asset / sha256 逻辑处理。
    """
    errors: List[str] = []
    entries: List[dict] = []
    try:
        _, atom_text = _http_get_text(RELEASES_ATOM, timeout)
        entries = _parse_atom_entries(atom_text)
    except Exception as e:  # noqa: BLE001
        errors.append(f"atom: {e}")
    tag = ""
    try:
        final_url, _ = _http_get_text(RELEASES_LATEST_PAGE, timeout)
        m = re.search(r"/releases/tag/([^/?#]+)", final_url or "")
        if m:
            tag = urllib.parse.unquote(m.group(1))
    except Exception as e:  # noqa: BLE001
        errors.append(f"latest: {e}")
    entry = None
    if tag:
        entry = next((x for x in entries if x["tag"] == tag), None)
    elif entries:
        entry = entries[0]
        tag = entry["tag"]
    if not tag:
        raise ValueError("；".join(errors) or "未找到 release")
    page_url = (entry or {}).get("url") or f"https://github.com/{OWNER_REPO}/releases/tag/{tag}"
    assets_url = RELEASES_EXPANDED_ASSETS + urllib.parse.quote(tag, safe="")
    try:
        _, assets_html = _http_get_text(assets_url, timeout)
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"获取发布资产失败：{e}") from e
    return {
        "tag_name": tag,
        "body": (entry or {}).get("notes") or "",
        "html_url": page_url,
        "published_at": (entry or {}).get("published") or "",
        "assets": _parse_expanded_assets_html(assets_html),
    }


def _release_fingerprint(data: dict) -> Tuple[str, str, int, str]:
    """release 的关键指纹：tag + 选中的 Windows 资产名 + 大小 + sha256 digest（用于多镜像交叉校验）。"""
    assets = data.get("assets") if isinstance(data.get("assets"), list) else []
    asset = pick_asset(assets) or {}
    digest = _sha256_from_asset(asset).lower()
    try:
        size = int(asset.get("size") or 0)
    except Exception:  # noqa: BLE001
        size = 0
    return (str(data.get("tag_name") or data.get("name") or "").strip(), str(asset.get("name") or ""), size, digest)


def _fetch_release_via_mirrors(timeout: float = 10.0) -> Tuple[dict, str]:
    """r31：直连全部失败后，通过公共只读镜像（``前缀 + GitHub API URL``）取 latest release。

    交叉校验：只有当一个以上镜像返回的 :func:`_release_fingerprint` 完全一致时才立即采信；若两个镜像给出
    不同指纹且没有多数一致的证据，拒绝使用并报错（不拿有争议的元数据去装程序）。只成功一个镜像时记录
    WARNING 后使用该结果（可用性优先，sha256 仍会在下载后校验）。返回 ``(release_json, 通道名)``。
    """
    mirrors = github_channels.api_mirrors()
    if not mirrors:
        raise RuntimeError("公共镜像通道已禁用或未配置")
    good = []  # [(name, data, fingerprint)]
    errors = []
    for m in mirrors:
        url = github_channels.mirror_url(m.prefix, RELEASES_API)
        try:
            data = _http_get_json(url, timeout)
            fp = _release_fingerprint(data)
            if not fp[0]:
                raise ValueError("响应缺少 tag_name")
            for other_name, _other_data, other_fp in good:
                if other_fp == fp:
                    logger.info("已通过公共镜像通道 %s（与 %s 交叉校验一致）获取最新版本信息：%s", m.name, other_name, fp[0])
                    return data, m.name
            good.append((m.name, data, fp))
            logger.info("公共镜像通道 %s 返回版本信息：%s（等待第二通道交叉校验）", m.name, fp[0])
        except Exception as e:  # noqa: BLE001 - 单个镜像失败只记日志，继续下一个
            errors.append(f"{m.name}: {e}")
            logger.warning("公共镜像通道 %s 获取 release 失败：%s", m.name, e)
    if good:
        distinct = {fp for _n, _d, fp in good}
        if len(distinct) > 1:
            raise RuntimeError("多个镜像通道返回的版本信息不一致，已拒绝使用：" + "；".join(n for n, _d, _f in good))
        name, data, fp = good[0]
        logger.warning("公共镜像通道仅 %s 可用，版本信息未能交叉校验（tag=%s，资产=%s，大小=%d）", name, fp[0], fp[1], fp[2])
        return data, name
    raise RuntimeError("；".join(errors) or "没有可用的公共镜像通道")


def _update_mirror_candidates(info: "UpdateInfo") -> List[Tuple[str, str]]:
    """直连资产 URL → 镜像候选 [(通道名, 镜像 URL)]（只对官方 github.com Release 资产生效）。"""
    if not github_channels.is_official_release_asset_url(info.asset_url):
        return []
    return [(m.name, github_channels.mirror_url(m.prefix, info.asset_url)) for m in github_channels.download_mirrors()]


def fetch_latest_update(current_version: str, timeout: float = 10.0) -> Tuple[Optional[UpdateInfo], str]:
    """请求 GitHub 最新 release 并判断是否需要更新。

    返回 ``(info, message)``：
    * 有更新：info 为 UpdateInfo，message 为 ""；
    * 已是最新：info None，message 为 "已是最新版本（...）"；
    * 请求失败/没有可用产物：info None，message 是中文原因（不抛异常）。
    """
    data: Optional[dict] = None
    api_error = ""
    try:
        data = _http_get_json(RELEASES_API, timeout)
    except urllib.error.HTTPError as e:
        if e.code == 403:
            api_error = "GitHub 接口访问受限（403，可能触发了限流），请稍后再试或手动打开 Releases 页面。"
        else:
            api_error = f"检查更新失败：GitHub 返回 HTTP {e.code}"
    except urllib.error.URLError as e:
        api_error = f"检查更新失败：无法连接 GitHub（{getattr(e, 'reason', e)}）"
    except Exception as e:  # noqa: BLE001
        api_error = f"检查更新失败：{e}"
    if data is None:
        # r21：API 限流/故障时自动走 Releases 网页备用通道
        logger.warning("GitHub API 检查更新失败（%s），尝试 Releases 网页备用通道", api_error)
        web_error = ""
        try:
            data = _fetch_release_via_web(timeout)
            logger.info("已通过 Releases 网页备用通道获取最新版本信息：%s", data.get("tag_name"))
        except Exception as e:  # noqa: BLE001
            web_error = str(e)
            logger.warning("Releases 网页备用通道也不可用：%s", e)
    if data is None:
        # r31：直连全挂（常见于没开 VPN / 节点失效）→ 公共只读镜像通道（gh-proxy.com / gh-proxy.org …）
        logger.warning("直连 GitHub 失败，尝试公共只读镜像通道检查更新")
        try:
            data, mirror_name = _fetch_release_via_mirrors(timeout)
            logger.info("已通过公共镜像通道 %s 获取更新信息（版本 %s）；安装包将优先直连、失败自动走镜像下载", mirror_name, data.get("tag_name"))
        except Exception as e:  # noqa: BLE001
            logger.warning("公共镜像通道也不可用：%s", e)
            return None, f"{api_error}（备用通道也不可用：{web_error}；镜像通道也不可用：{e}）"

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
    # r19：校验值优先取 release 正文里的 sha256；正文没有时退回资产自带的 digest 字段
    sha = parse_sha256(notes, str(asset.get("name") or "")) or _sha256_from_asset(asset)
    info = UpdateInfo(
        version=version,
        notes=notes,
        page_url=str(data.get("html_url") or RELEASES_PAGE),
        asset_name=str(asset.get("name") or ""),
        asset_url=str(asset.get("browser_download_url") or ""),
        asset_size=int(asset.get("size") or 0),
        sha256=sha,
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
    """下载安装包到 dest_dir/info.asset_name；每 1% 回报一次进度。

    * 文件 < 1MB 或内容看起来是 HTML → ValueError；
    * info.sha256 非空且不匹配 → ValueError（半成品改名为 .part，不留在原路径）；
    * cancel() 返回 True → RuntimeError("已取消")。

    r23：服务器支持 HTTP Range（GitHub Release 资产直链支持，返回 206 + Content-Range）且文件 >= 4MB 时，
    用 ``DOWNLOAD_CONNECTIONS`` 条连接并行下载 8 MB 分片；每条连接各自按块读写，某个分片卡死/断线
    只重连该分片并从**已写入的偏移**续传，不重下整个文件。服务器不支持 Range（或探测失败）时退回
    原来的单连接流式下载。两种路径最后都做同样的大小 + sha256 校验，成功后原子改名到目标路径。
    """
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / info.asset_name
    if not info.asset_url:
        raise ValueError("没有下载地址（asset_url 为空）")
    global _DOWNLOADING_COUNT
    _DOWNLOADING_COUNT += 1
    try:
        # r31：直连下载失败（连不上 GitHub 的资产主机）→ 依次尝试公共只读镜像前缀；校验规则不变。
        # 直连若拿到的是损坏/被篡改内容（ValueError：HTML/大小/sha256 不符）立即失败，不换源掩盖问题；
        # 镜像自身返回坏内容时换下一个镜像，最后仍失败则保留原始错误。
        candidates: List[Tuple[str, str]] = [("GitHub 直连", info.asset_url)] + _update_mirror_candidates(info)
        errors: List[str] = []
        last_exc: Optional[BaseException] = None
        for idx, (label, url) in enumerate(candidates):
            attempt = info if idx == 0 else replace(info, asset_url=url)
            try:
                if idx > 0 and progress is not None:
                    try:
                        progress(0, f"GitHub 直连下载失败，改用公共镜像通道 {label} 重试…")
                    except Exception:  # noqa: BLE001
                        pass
                path = _download_with_acceleration(attempt, dest, progress=progress, cancel=cancel)
                if idx > 0:
                    logger.info("已通过公共镜像通道 %s 下载更新包：%s", label, info.asset_name)
                return path
            except Exception as e:  # noqa: BLE001
                cancelled = (cancel is not None and cancel()) or (isinstance(e, RuntimeError) and "已取消" in str(e))
                if cancelled:
                    raise
                if idx == 0 and isinstance(e, ValueError):
                    raise  # 直连有响应但内容不合法（校验失败/HTML）→ 原样报错，不尝试镜像
                errors.append(f"{label}: {e}")
                last_exc = e
                logger.warning("下载更新包失败（通道 %s）：%s", label, e)
                if idx == len(candidates) - 1:
                    break
        if isinstance(last_exc, ValueError):
            raise last_exc
        if len(candidates) <= 1 and isinstance(last_exc, Exception):
            raise last_exc  # 非官方 GitHub 地址（本地测试服务器等）或镜像被禁用：保持旧行为原样抛出
        if isinstance(last_exc, Exception):
            raise RuntimeError("更新包下载失败：" + "；".join(errors)) from last_exc
        raise RuntimeError("更新包下载失败：" + "；".join(errors))
    finally:
        _DOWNLOADING_COUNT = max(0, _DOWNLOADING_COUNT - 1)


class _RangeUnsupported(Exception):
    """分片请求没有得到 206 → 该服务器/代理不支持 Range，整次下载退回单连接。"""


def _download_with_acceleration(
    info: UpdateInfo,
    dest: Path,
    progress: Optional[Callable[[int, str], None]] = None,
    cancel: Optional[Callable[[], bool]] = None,
) -> Path:
    """r23：探测 Range 支持 → 能并行就并行，否则单连接。"""
    plan = _probe_range(info.asset_url, cancel=cancel, timeout=DOWNLOAD_READ_TIMEOUT)
    if plan is not None:
        total, validator = plan
        if total >= DOWNLOAD_MIN_PARALLEL_BYTES and total >= MIN_ASSET_BYTES and DOWNLOAD_CONNECTIONS > 1:
            try:
                return _download_parallel(
                    info, dest, total=total, validator=validator, progress=progress, cancel=cancel
                )
            except _RangeUnsupported:
                logger.info("下载服务器不支持 Range 分片，退回单连接下载：%s", info.asset_name)
    return _download_update_inner(info, dest, progress=progress, cancel=cancel)


def _probe_range(
    url: str,
    cancel: Optional[Callable[[], bool]] = None,
    timeout: float = 20.0,
) -> Optional[Tuple[int, str]]:
    """发一个 ``Range: bytes=0-0`` 探测请求：返回 (文件总字节数, 校验标识 ETag/Last-Modified)；不支持返回 None。"""
    if not url:
        return None
    if cancel is not None and cancel():
        return None
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/octet-stream",
                "Accept-Encoding": "identity",
                "Range": "bytes=0-0",
            },
        )
        with urlopen(req, timeout=timeout) as resp:  # type: ignore[attr-defined]
            status = getattr(resp, "status", None)
            if status is None:
                try:
                    status = resp.getcode()
                except Exception:  # noqa: BLE001
                    status = None
            if status != 206:
                return None
            headers = getattr(resp, "headers", None)
            content_range = ""
            validator = ""
            if headers is not None:
                content_range = str(headers.get("Content-Range") or "")
                validator = str(headers.get("ETag") or headers.get("Last-Modified") or "")
            m = re.match(r"bytes\s+0-0/(\d+)", content_range.strip())
            if not m:
                return None
            total = int(m.group(1))
            try:
                resp.read(1)
            except Exception:  # noqa: BLE001
                pass
            if total <= 0:
                return None
            return total, validator
    except Exception as e:  # noqa: BLE001 - 探测失败只意味着走单连接
        logger.debug("Range 探测失败（将使用单连接下载）：%s", e)
        return None


def _download_parallel(
    info: UpdateInfo,
    dest: Path,
    total: int,
    validator: str,
    progress: Optional[Callable[[int, str], None]] = None,
    cancel: Optional[Callable[[], bool]] = None,
) -> Path:
    """r23：多连接分片下载（每个分片独立重试 + 从已写入偏移续传），全部到齐后统一校验。"""
    work = dest.with_name(dest.name + ".dlpart")
    seg_size = max(1, int(DOWNLOAD_SEGMENT_BYTES))
    segments = []
    offset = 0
    while offset < total:
        end = min(total - 1, offset + seg_size - 1)
        segments.append((offset, end))
        offset = end + 1
    workers = max(1, min(int(DOWNLOAD_CONNECTIONS), len(segments)))

    # 预分配文件（不实际写零到磁盘，NTFS 上很快）；各线程用独立的 r+b 句柄按偏移写入
    with open(work, "wb") as f:
        f.truncate(total)

    lock = threading.Lock()
    abort = threading.Event()
    state = {"done": 0, "last_percent": -1}
    started_at = time.monotonic()

    def report(force_final: bool = False) -> None:
        if progress is None:
            return
        with lock:
            percent = min(100, int(state["done"] * 100 / total))
            if percent == state["last_percent"] and not force_final:
                return
            state["last_percent"] = percent
        if percent >= 100 and not force_final:
            # 100% 留给校验通过后的「下载完成」消息
            percent = 99
        try:
            elapsed = max(0.001, time.monotonic() - started_at)
            speed = state["done"] / elapsed / (1024 * 1024)
            progress(percent, f"正在下载 {info.asset_name}（{percent}%，{speed:.1f} MB/s，{workers} 个连接并行）")
        except Exception:  # noqa: BLE001 - 进度回调异常不影响下载
            logger.debug("下载进度回调异常", exc_info=True)

    def cancelled() -> bool:
        return abort.is_set() or (cancel is not None and cancel())

    def fetch_segment(start: int, end: int) -> None:
        pos = start
        last_err: Optional[Exception] = None
        for attempt in range(1, int(DOWNLOAD_MAX_ATTEMPTS) + 1):
            if cancelled():
                raise RuntimeError("已取消")
            try:
                req = urllib.request.Request(
                    info.asset_url,
                    headers={
                        "User-Agent": USER_AGENT,
                        "Accept": "application/octet-stream",
                        "Accept-Encoding": "identity",
                        "Range": f"bytes={pos}-{end}",
                    },
                )
                with urlopen(req, timeout=DOWNLOAD_READ_TIMEOUT) as resp:  # type: ignore[attr-defined]
                    status = getattr(resp, "status", None)
                    if status is None:
                        try:
                            status = resp.getcode()
                        except Exception:  # noqa: BLE001
                            status = None
                    if status != 206:
                        raise _RangeUnsupported(f"分片请求返回 HTTP {status}")
                    headers = getattr(resp, "headers", None)
                    content_range = ""
                    if headers is not None:
                        content_range = str(headers.get("Content-Range") or "")
                        etag = str(headers.get("ETag") or "")
                        if validator and etag and etag != validator:
                            raise ValueError("更新包在下载过程中发生了变化（ETag 不一致），请重新检查更新")
                    m = re.match(r"bytes\s+(\d+)-(\d+)/(\d+)", content_range.strip())
                    if not m or int(m.group(1)) != pos or int(m.group(3)) != total:
                        raise _RangeUnsupported(f"Content-Range 不符合预期：{content_range!r}")
                    with open(work, "r+b") as f:
                        f.seek(pos)
                        while pos <= end:
                            if cancelled():
                                raise RuntimeError("已取消")
                            chunk = resp.read(min(256 * 1024, end - pos + 1))
                            if not chunk:
                                break
                            f.write(chunk)
                            pos += len(chunk)
                            with lock:
                                state["done"] += len(chunk)
                            report()
                        f.flush()
                if pos <= end:
                    raise ConnectionError(f"连接提前结束：分片 {start}-{end} 只收到 {pos - start} 字节")
                return
            except RuntimeError:
                raise
            except _RangeUnsupported:
                raise
            except ValueError:
                raise
            except Exception as e:  # noqa: BLE001 - 网络抖动：退避后从 pos 续传
                last_err = e
                if cancelled():
                    raise RuntimeError("已取消") from e
                if attempt >= int(DOWNLOAD_MAX_ATTEMPTS):
                    break
                wait = float(DOWNLOAD_RETRY_BACKOFF) * attempt
                logger.info(
                    "下载连接出错（分片 %d-%d，已写入到偏移 %d，第 %d/%d 次）：%s；%.1f 秒后断点续传",
                    start, end, pos, attempt, int(DOWNLOAD_MAX_ATTEMPTS), e, wait,
                )
                time.sleep(min(wait, 5.0))
        raise ConnectionError(f"下载失败（分片 {start}-{end} 重试 {DOWNLOAD_MAX_ATTEMPTS} 次后仍失败）：{last_err}")

    try:
        from concurrent.futures import ThreadPoolExecutor, as_completed

        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="vc-dl") as pool:
            futures = [pool.submit(fetch_segment, s, e) for s, e in segments]
            first_error: Optional[BaseException] = None
            for fut in as_completed(futures):
                exc = fut.exception()
                if exc is not None:
                    abort.set()
                    if first_error is None:
                        first_error = exc
            if first_error is not None:
                raise first_error
        if work.stat().st_size != total:
            raise ValueError(f"下载的文件大小不符（期望 {total}，实际 {work.stat().st_size}）")
        first = b""
        with open(work, "rb") as f:
            first = f.read(512)
        head = first.lstrip().lower()
        if head.startswith(b"<html") or b"<html" in head or head.startswith(b"<!doctype html"):
            raise ValueError("下载到的内容是 HTML 页面而不是安装包（可能需要代理/登录）")
        if info.sha256:
            actual = sha256_of_file(work)
            if actual.lower() != info.sha256.lower():
                raise ValueError(f"安装包校验失败（sha256 不一致：期望 {info.sha256[:12]}…，实际 {actual[:12]}…）")
        os.replace(work, dest)
        logger.info("多连接下载完成并校验通过：%s（%d 字节，%d 个分片 / %d 个连接）", info.asset_name, total, len(segments), workers)
        if progress is not None:
            progress(100, f"下载完成：{info.asset_name}")
        return dest
    except _RangeUnsupported:
        abort.set()
        _discard_partial(work)
        raise
    except Exception:
        abort.set()
        _discard_partial(work)
        raise


def _download_update_inner(
    info: UpdateInfo,
    dest: Path,
    progress: Optional[Callable[[int, str], None]] = None,
    cancel: Optional[Callable[[], bool]] = None,
) -> Path:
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
    # r19 实测：DETACHED_PROCESS 下 PowerShell 脚本根本不会执行、cmd 的 `| find` 管道会永久卡死；
    # 改用 CREATE_NO_WINDOW（隐藏控制台、不弹黑窗，但子进程/管道/脚本都正常工作）+ 独立进程组，
    # 并重定向 stdio，避免占用被覆盖程序的控制台。
    kwargs: dict = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        )
    return kwargs


def install_installer(installer_path: Path) -> List[str]:
    """启动 Inno Setup 静默安装（原地覆盖升级）并返回 argv。

    /SILENT 只显示进度不提问；/CLOSEAPPLICATIONS 保留在命令行里（安装器的 CloseApplications=no，
    并不会真的关闭占用文件的程序）；/NORESTART 不自动重启系统；/SP- 跳过「准备安装」提示。

    注意：这只是直接启动安装器；应用仍在运行时安装器会以「VideoCaptioner 正在运行，无法覆盖安装」
    中止。应用内自动更新请使用 ``install_installer_after_exit``（等程序退出后再安装）。
    """
    installer_path = Path(installer_path)
    argv = [str(installer_path), "/SILENT", "/CLOSEAPPLICATIONS", "/NORESTART", "/SP-"]
    subprocess.Popen(argv, **_detach_kwargs())  # noqa: S603 - 启动的是刚校验过的官方安装包
    return argv


def _ps_single_quote(value: object) -> str:
    """PowerShell 单引号字符串字面量（内部单引号写成两个）。"""
    return "'" + str(value).replace("'", "''") + "'"


_INSTALLER_WAIT_TEMPLATE = r"""$ErrorActionPreference = 'SilentlyContinue'
$log = __LOG__
function Write-Log([string]$message) {
    try {
        Add-Content -LiteralPath $log -Value ((Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' ' + $message) -Encoding UTF8
    } catch { }
}
function Start-App {
    param([string]$path, [string]$why)
    if ($path -and (Test-Path -LiteralPath $path)) {
        try {
            Start-Sleep -Milliseconds 500
            Start-Process -FilePath $path -WorkingDirectory (Split-Path -Parent $path)
            Write-Log ($why + ': ' + $path)
        } catch {
            Write-Log ('failed to start ' + $path + ': ' + $_.Exception.Message)
        }
    }
}
$oldPid = __PID__
Write-Log ('[update] helper started, waiting for old process ' + $oldPid + ' to exit')
$deadline = (Get-Date).AddSeconds(__PID_SECONDS__)
while ((Get-Date) -lt $deadline) {
    if (-not (Get-Process -Id $oldPid -ErrorAction SilentlyContinue)) { break }
    Start-Sleep -Milliseconds 300
}
if (Get-Process -Id $oldPid -ErrorAction SilentlyContinue) {
    Write-Log '[update] timed out waiting for the old process; nothing was installed'
    exit 2
}
Write-Log '[update] old process exited; waiting for VideoCaptioner.exe / videocaptioner-cli.exe (watchdog) to exit'
$deadline = (Get-Date).AddSeconds(__IMAGE_SECONDS__)
$names = @('VideoCaptioner', 'videocaptioner-cli')
$left = @(Get-Process -Name $names -ErrorAction SilentlyContinue)
while ($left.Count -gt 0 -and (Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 300
    $left = @(Get-Process -Name $names -ErrorAction SilentlyContinue)
}
if ($left.Count -gt 0) {
    $ids = ($left | ForEach-Object { $_.ProcessName + ':' + $_.Id }) -join ', '
    Write-Log ('[update] still running: ' + $ids + ' -> skip installer (it refuses to overwrite while running); reopening current version')
    Start-App -path __RELAUNCH__ -why '[update] reopened existing version'
    exit 3
}
Start-Sleep -Milliseconds __SETTLE_MS__
$setup = __SETUP__
Write-Log ('[update] running silent installer: ' + $setup)
$code = -1
try {
    $p = Start-Process -FilePath $setup -ArgumentList '/SILENT','/CLOSEAPPLICATIONS','/NORESTART','/SP-' -PassThru -Wait -ErrorAction Stop
    if ($p) { $code = $p.ExitCode }
} catch {
    Write-Log ('[update] failed to start installer: ' + $_.Exception.Message)
}
Write-Log ('[update] installer exit code: ' + $code)
if ($code -eq 0) {
    Write-Log '[update] installer finished successfully'
    Start-App -path __RELAUNCH__ -why '[update] launched new version'
}
elseif ($code -eq 3010) {
    Write-Log '[update] installer requested a reboot (3010); reopening the app'
    Start-App -path __RELAUNCH__ -why '[update] launched new version'
}
else {
    Write-Log '[update] installer did not complete (see Setup log in %TEMP%); reopening the existing version'
    Start-App -path __RELAUNCH__ -why '[update] reopened existing version'
}
exit 0
"""


def installer_update_log_path() -> Path:
    """r19：安装器等待器的日志文件（%TEMP%\\VideoCaptioner_update_install.log）。"""
    return Path(tempfile.gettempdir()) / "VideoCaptioner_update_install.log"


def build_installer_wait_script(
    installer_path: Path,
    wait_pid: int,
    relaunch_exe: Optional[Path] = None,
    log_path: Optional[Path] = None,
    wait_pid_seconds: int = 180,
    wait_images_seconds: int = 30,
    settle_ms: int = 800,
) -> str:
    """生成等待器 PowerShell 脚本正文（纯函数，便于离线测试）。"""
    relaunch = Path(relaunch_exe) if relaunch_exe else None
    return (
        _INSTALLER_WAIT_TEMPLATE.replace("__LOG__", _ps_single_quote(Path(log_path) if log_path else installer_update_log_path()))
        .replace("__PID_SECONDS__", str(int(wait_pid_seconds)))
        .replace("__PID__", str(int(wait_pid)))
        .replace("__IMAGE_SECONDS__", str(int(wait_images_seconds)))
        .replace("__RELAUNCH__", _ps_single_quote(relaunch) if relaunch else "''")
        .replace("__SETTLE_MS__", str(int(settle_ms)))
        .replace("__SETUP__", _ps_single_quote(Path(installer_path)))
    )


def install_installer_after_exit(
    installer_path: Path,
    wait_pid: int,
    relaunch_exe: Optional[Path] = None,
    script_dir: Optional[Path] = None,
    log_path: Optional[Path] = None,
) -> Path:
    """r19：启动「等旧进程（及看门狗）退出 → 静默安装 → 重新启动」的等待器，返回脚本路径。

    等待器是独立的 PowerShell 进程（不占用被覆盖的 exe/dll）。调用方（UpdateDialog）在调用本函数
    之后必须让当前程序真正退出，否则等待器会在超时后放弃（退出码 2，什么都不装）。
    """
    installer_path = Path(installer_path)
    out_dir = Path(script_dir) if script_dir else Path(tempfile.gettempdir())
    out_dir.mkdir(parents=True, exist_ok=True)
    script = out_dir / f"VideoCaptioner_install_update_{int(wait_pid)}.ps1"
    script.write_text(
        build_installer_wait_script(installer_path, int(wait_pid), relaunch_exe=relaunch_exe, log_path=log_path),
        encoding="utf-8-sig",  # Windows PowerShell 5.1 需要 BOM 才能正确读取含非 ASCII 路径的脚本
    )
    proc = subprocess.Popen(  # noqa: S603 - 启动的是本函数刚写出的等待器脚本
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        **_detach_kwargs(),
    )
    _remember_helper_pid(proc)
    logger.info("已启动安装器等待器（等 pid %s 退出后静默安装）：%s", wait_pid, script)
    return script


def _portable_extract_command(zip_path: Path, target_dir: Path) -> str:
    """便携 zip 的解压+覆盖命令（PowerShell -Command 的内联脚本）。

    先解压到 %TEMP% 下的独立临时目录，再把压缩包内层 ``VideoCaptioner\\`` 的内容复制到程序目录；
    这样既不会在程序目录里套出第二层 ``VideoCaptioner\\``，也不会把新 exe 放到旧 exe 旁边不生效。
    """
    ps_zip = str(zip_path).replace("'", "''").replace("%", "%%")
    ps_dir = str(target_dir).replace("'", "''").replace("%", "%%")
    return (
        "$ErrorActionPreference='Stop'; "
        "$tmp=Join-Path $env:TEMP ('vc_update_' + [guid]::NewGuid().ToString('N')); "
        "$code=0; "
        "try { "
        f"Expand-Archive -LiteralPath '{ps_zip}' -DestinationPath $tmp -Force; "
        "$src=Join-Path $tmp 'VideoCaptioner'; "
        "if (-not (Test-Path -LiteralPath (Join-Path $src 'VideoCaptioner.exe'))) { $src=$tmp }; "
        "if (-not (Test-Path -LiteralPath (Join-Path $src 'VideoCaptioner.exe'))) { throw 'archive does not contain VideoCaptioner.exe' }; "
        f"New-Item -ItemType Directory -Path '{ps_dir}' -Force | Out-Null; "
        f"Copy-Item -Path (Join-Path $src '*') -Destination '{ps_dir}' -Recurse -Force; "
        "Write-Output 'extract ok' "
        "} catch { $code=1; Write-Output ('extract failed: ' + $_.Exception.Message) } "
        "finally { try { Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue } catch { } }; "
        "exit $code"
    )


def install_portable_zip(zip_path: Path, target_dir: Path, app_exe: str, wait_pid: int) -> Path:
    """生成并启动便携版升级脚本：等当前进程（及看门狗）退出 → 解压到临时目录并把内层内容覆盖到
    ``target_dir`` → 重新启动 ``app_exe``。返回脚本路径。

    调用方在调用之后必须让当前程序真正退出（同 ``install_installer_after_exit``）。
    过程日志追加到 ``%TEMP%\\VideoCaptioner_update_portable.log``。
    """
    zip_path = Path(zip_path)
    target_dir = Path(target_dir)
    app_exe = str(app_exe)
    script = Path(tempfile.gettempdir()) / f"VideoCaptioner_update_{os.getpid()}.bat"
    pid = int(wait_pid)
    ps_cmd = _portable_extract_command(zip_path, target_dir)
    bat_app = app_exe.replace("%", "%%")
    lines = [
        "@echo off",
        "chcp 65001 >nul",
        'set "LOG=%TEMP%\\VideoCaptioner_update_portable.log"',
        f'echo [%date% %time%] portable update helper started (pid {pid})>>"%LOG%"',
        ":wait_pid",
        f'tasklist /FI "PID eq {pid}" 2>nul | find "{pid}" >nul',
        "if not errorlevel 1 (",
        "  ping -n 2 127.0.0.1 >nul",
        "  goto wait_pid",
        ")",
        f'echo [%date% %time%] old process {pid} exited; waiting for watchdog>>"%LOG%"',
        "set TRIES=0",
        ":wait_cli",
        'tasklist /FI "IMAGENAME eq videocaptioner-cli.exe" 2>nul | find /I "videocaptioner-cli.exe" >nul',
        "if errorlevel 1 goto extract",
        "set /a TRIES+=1",
        "if %TRIES% GEQ 30 goto extract",
        "ping -n 2 127.0.0.1 >nul",
        "goto wait_cli",
        ":extract",
        "ping -n 2 127.0.0.1 >nul",
        # 解压脚本的成功/失败说明追加进日志（stdout/stderr 已由 _detach_kwargs 重定向到 DEVNULL）
        'powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "' + ps_cmd + '" >>"%LOG%" 2>&1',
        "if errorlevel 1 (",
        # 注意：括号块里的 echo 文案不能含半角括号，否则 cmd 会把它当成块结束符
        '  echo [%date% %time%] extract/copy failed; not restarting - see extract output above>>"%LOG%"',
        "  exit /b 1",
        ")",
        f'echo [%date% %time%] files replaced, restarting "{bat_app}">>"%LOG%"',
        f'start "" "{bat_app}"',
        "exit /b 0",
        "",
    ]
    script.write_text("\r\n".join(lines), encoding="utf-8")
    proc = subprocess.Popen(["cmd.exe", "/c", str(script)], **_detach_kwargs())  # noqa: S603
    _remember_helper_pid(proc)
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
    "update_helper_pids",
    "installer_update_log_path",
    "build_installer_wait_script",
    "install_installer_after_exit",
    "install_portable_zip",
    "update_from_source",
    "release_download_dir",
    "is_downloading_update",
    "shutil",
]
