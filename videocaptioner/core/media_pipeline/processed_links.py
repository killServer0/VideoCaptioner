"""已成功处理过的网盘链接记录（剪贴板自动处理用它去重）。

存放：``APPDATA_PATH/media_pipeline/processed_links.json``（与页面 ui_settings.json 同目录）。
键：``<netdisk>:<share_id>``（如 ``baidu:1AbCdEf`` / ``quark:abc123``），**不含 pwd** ——
同一分享换了写法/少了提取码仍是同一个资源，成功过一次就不再自动处理。

只记录「任务成功完成」（PipelineStatus.COMPLETED，含「没有找到视频」这种正常结束）；
失败 / 取消 / 被停止的不记录，之后重新复制该链接仍会再试。
手动点「开始处理」不查这张表（用户明确要求重跑时照常跑）；剪贴板自动处理会跳过表里的链接。
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, Set

from ..utils.logger import setup_logger
from .link_parse import ParsedLink

logger = setup_logger("media_pipeline.processed_links")

_LOCK = threading.RLock()
_VERSION = 1


def store_path() -> Path:
    """记录文件路径（运行时取 APPDATA_PATH，便于测试 monkeypatch）。"""
    import videocaptioner.config as vc_config

    return Path(vc_config.APPDATA_PATH) / "media_pipeline" / "processed_links.json"


def link_key(link: ParsedLink) -> str:
    """去重键：平台 + 分享 ID。"""
    return f"{link.netdisk.value}:{link.share_id}"


def _empty() -> Dict[str, Any]:
    return {"version": _VERSION, "items": {}}


def _load() -> Dict[str, Any]:
    p = store_path()
    if not p.is_file():
        return _empty()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
            raise ValueError("bad processed_links.json shape")
        return {"version": _VERSION, "items": data["items"]}
    except Exception:  # noqa: BLE001
        logger.warning("processed_links.json 损坏或不可读，按空记录处理：%s", p)
        return _empty()


def _save(data: Dict[str, Any]) -> None:
    p = store_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def load_processed_keys() -> Set[str]:
    """所有已成功处理过的链接键。"""
    with _LOCK:
        return set(_load()["items"].keys())


def is_processed(link: ParsedLink) -> bool:
    """这条链接之前是否已成功处理过。"""
    with _LOCK:
        return link_key(link) in _load()["items"]


def mark_processed(link: ParsedLink) -> None:
    """记录一条成功处理过的链接（重复记录会刷新时间）。"""
    with _LOCK:
        data = _load()
        data["items"][link_key(link)] = {
            "netdisk": link.netdisk.value,
            "share_id": link.share_id,
            "url": link.canonical_url(),
            "processed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        _save(data)


def clear_processed() -> None:
    """清空记录（不删文件，写回空 items）。"""
    with _LOCK:
        _save(_empty())


def processed_count() -> int:
    with _LOCK:
        return len(_load()["items"])
