"""r31：GitHub 公共只读镜像通道（VPN 连不上 GitHub 时的「补救渠道」）。

适用范围（重要）
----------------
* **只用于公开只读数据**：检查更新（release 元数据）、下载更新安装包、下载 GitHub CLI 官方压缩包。
* **绝不用于带凭据的请求**：登录 GitHub、创建 issue、上传反馈日志附件都要携带用户的 GitHub 令牌。
  公共镜像/加速站是第三方中转，把令牌交给它等于把账号交给陌生人；因此这些功能仍然直连
  GitHub（或走用户自己配置的可信代理，如 ``HTTPS_PROXY`` / 系统代理）。软件不会静默把令牌发给镜像。

内置通道（2026-12-28 在本机「VPN 节点失效、直连 GitHub TLS 全部失败」时实测可达并可用）
--------------------------------------------------------------------------------------
* ``gh-proxy.com``   —— 支持 GitHub API 只读 GET、Release 资产下载（Range/206）、git 读操作
* ``gh-proxy.org``   —— 同上（第二意见：与第一个通道交叉校验 release 指纹）
* ``ghproxy.net``    —— 仅用于 Release 资产下载（API 返回 403，不列入 API 通道）

用户可用环境变量覆盖：
* ``VIDEOCAPTIONER_GITHUB_MIRRORS``：逗号分隔的镜像前缀，例如 ``https://gh-proxy.com/,https://ghproxy.net/``，
  会排在默认通道之前（每个前缀都必须是形如 ``https://host/`` 的「URL 前缀型」反代：
  ``前缀 + 原始 GitHub URL`` 即得镜像地址）。
* ``VIDEOCAPTIONER_DISABLE_GITHUB_MIRRORS=1``：完全关闭镜像回退，只走直连。

第三方通道可能限速、下线或改行为，所以只作为**直连失败后的回退**；直连可用时永远优先直连。
"""

from __future__ import annotations

import os
import urllib.parse
from dataclasses import dataclass
from typing import List


@dataclass(frozen=True)
class MirrorChannel:
    name: str
    prefix: str
    supports_api: bool = True
    supports_download: bool = True


# 顺序即回退优先级。仅收录实测可用的；失效的会自动被跳过（失败只记日志）。
BUILTIN_MIRRORS: tuple = (
    MirrorChannel("gh-proxy.com", "https://gh-proxy.com/", True, True),
    MirrorChannel("gh-proxy.org", "https://gh-proxy.org/", True, True),
    MirrorChannel("ghproxy.net", "https://ghproxy.net/", False, True),
)

_ENV_MIRRORS = "VIDEOCAPTIONER_GITHUB_MIRRORS"
_ENV_DISABLE = "VIDEOCAPTIONER_DISABLE_GITHUB_MIRRORS"


def mirrors_disabled() -> bool:
    return str(os.environ.get(_ENV_DISABLE, "")).strip().lower() in ("1", "true", "yes", "on")


def _custom_mirrors() -> List[MirrorChannel]:
    raw = str(os.environ.get(_ENV_MIRRORS, "") or "")
    out: List[MirrorChannel] = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        if not item.lower().startswith(("https://", "http://")):
            continue
        prefix = item.rstrip("/") + "/"
        host = urllib.parse.urlsplit(prefix).hostname or prefix
        out.append(MirrorChannel(f"custom:{host}", prefix, True, True))
    return out


def api_mirrors() -> List[MirrorChannel]:
    """返回可用于匿名只读 GitHub API 的镜像（自定义在前，其次内置）。禁用时返回空列表。"""
    if mirrors_disabled():
        return []
    out = _custom_mirrors()
    out += [m for m in BUILTIN_MIRRORS if m.supports_api]
    # 去重（按前缀）
    seen = set()
    uniq = []
    for m in out:
        if m.prefix not in seen:
            seen.add(m.prefix)
            uniq.append(m)
    return uniq


def download_mirrors() -> List[MirrorChannel]:
    """返回可用于下载 GitHub Release 资产的镜像。"""
    if mirrors_disabled():
        return []
    out = _custom_mirrors()
    out += [m for m in BUILTIN_MIRRORS if m.supports_download]
    seen = set()
    uniq = []
    for m in out:
        if m.prefix not in seen:
            seen.add(m.prefix)
            uniq.append(m)
    return uniq


def mirror_url(prefix: str, original_url: str) -> str:
    """拼接「URL 前缀型」反代地址：``prefix + 原始 GitHub URL``。"""
    return prefix.rstrip("/") + "/" + str(original_url or "").lstrip("/")


def is_official_api_url(url: str) -> bool:
    """是否直连 GitHub 官方 API（只有这种 URL 才值得回退镜像；本地假服务器/其它地址不回退）。"""
    try:
        p = urllib.parse.urlsplit(str(url or ""))
        return p.scheme == "https" and (p.hostname or "").lower() == "api.github.com"
    except Exception:  # noqa: BLE001
        return False


def is_official_release_asset_url(url: str) -> bool:
    """是否直连 GitHub 官方 Release 资产（``https://github.com/<owner>/<repo>/releases/download/...``）。"""
    try:
        p = urllib.parse.urlsplit(str(url or ""))
        return (
            p.scheme == "https"
            and (p.hostname or "").lower() == "github.com"
            and "/releases/download/" in (p.path or "")
        )
    except Exception:  # noqa: BLE001
        return False


def describe_channels() -> str:
    """给日志/诊断用的一行摘要（不含任何凭据）。"""
    if mirrors_disabled():
        return "公共镜像通道：已禁用（VIDEOCAPTIONER_DISABLE_GITHUB_MIRRORS）"
    names = [m.name for m in download_mirrors()]
    return "公共镜像通道（仅公开只读数据）：" + ("、".join(names) if names else "无")


__all__ = [
    "BUILTIN_MIRRORS",
    "MirrorChannel",
    "api_mirrors",
    "describe_channels",
    "download_mirrors",
    "is_official_api_url",
    "is_official_release_asset_url",
    "mirror_url",
    "mirrors_disabled",
]
