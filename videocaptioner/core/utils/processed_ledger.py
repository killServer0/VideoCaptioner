"""r15：自动批量处理 —— 已处理视频记录表 + 监听文件夹的持久化存储。

存放在 ``APPDATA_PATH/auto_batch/state.json``（随用户数据一起被卸载程序清除）：

* ``folders``   —— 用户指定监听的文件夹列表（绝对路径，保持添加顺序，去重）；
* ``processed`` —— 已成功处理过的视频记录表，键为规范化路径（Windows 下不区分大小写），
  值为 {path, name, size, processed_at, source, output}。

设计要点：
* 纯 JSON 原子写入（临时文件 + os.replace），线程安全（RLock）；
* 任何 I/O/损坏异常只记日志不抛出 —— 记录表失败绝不能影响任务本身；
* APPDATA_PATH 每次调用时从 videocaptioner.config 读取，便于测试替换。
"""

from __future__ import annotations

import copy
import json
import os
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from videocaptioner.core.utils.logger import setup_logger

logger = setup_logger("processed_ledger")

STATE_VERSION = 1
AUTO_BATCH_DIR_NAME = "auto_batch"
STATE_FILE_NAME = "state.json"

_LOCK = threading.RLock()


def _config_module():
    import videocaptioner.config as cfg

    return cfg


def state_path() -> Path:
    """记录表/监听文件夹的状态文件位置（每次读取 APPDATA_PATH，便于测试替换）。"""
    return Path(_config_module().APPDATA_PATH) / AUTO_BATCH_DIR_NAME / STATE_FILE_NAME


def normalize_key(path: str) -> str:
    """把路径规范化为记录表键（绝对路径 + normpath + normcase）。"""
    return os.path.normcase(os.path.normpath(os.path.abspath(str(path))))


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _empty() -> dict:
    return {"version": STATE_VERSION, "folders": [], "processed": {}}


def _normalize(raw: object) -> dict:
    if not isinstance(raw, dict):
        return _empty()
    folders_raw = raw.get("folders")
    folders: List[str] = []
    seen = set()
    if isinstance(folders_raw, list):
        for f in folders_raw:
            if not isinstance(f, str) or not f.strip():
                continue
            canonical = os.path.abspath(os.path.normpath(f))
            key = normalize_key(canonical)
            if key in seen:
                continue
            seen.add(key)
            folders.append(canonical)
    processed_raw = raw.get("processed")
    processed: Dict[str, dict] = {}
    if isinstance(processed_raw, dict):
        for key, item in processed_raw.items():
            if not isinstance(item, dict):
                continue
            p = item.get("path")
            if not isinstance(p, str) or not p:
                p = str(key)
            nk = normalize_key(str(key))
            rec = {
                "path": p,
                "name": str(item.get("name") or os.path.basename(p)),
                "size": int(item.get("size") or 0),
                "processed_at": str(item.get("processed_at") or ""),
                "source": str(item.get("source") or ""),
                "output": str(item.get("output") or ""),
            }
            processed[nk] = rec
    return {"version": STATE_VERSION, "folders": folders, "processed": processed}


def _load_raw() -> dict:
    path = state_path()
    try:
        if not path.exists():
            return _empty()
        with open(path, encoding="utf-8") as fh:
            return _normalize(json.load(fh))
    except Exception as e:  # noqa: BLE001 - 损坏当空处理
        logger.warning("读取自动批量处理记录表失败，按空记录处理：%s (%s)", path, e)
        return _empty()


def _save_raw(data: dict) -> bool:
    path = state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.parent / f".state-{uuid.uuid4().hex[:8]}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("写入自动批量处理记录表失败：%s (%s)", path, e)
        return False


def load_state() -> dict:
    """返回当前状态副本：{"version", "folders": [...], "processed": {...}}。"""
    with _LOCK:
        return copy.deepcopy(_load_raw())


# --------------------------------------------------------------------- 监听文件夹


def load_folders() -> List[str]:
    with _LOCK:
        return list(_load_raw()["folders"])


def add_folder(path: str) -> bool:
    """添加监听文件夹（必须存在且是目录；已存在时返回 False）。"""
    try:
        if not path or not os.path.isdir(path):
            return False
        canonical = os.path.abspath(os.path.normpath(str(path)))
    except Exception:  # noqa: BLE001
        return False
    key = normalize_key(canonical)
    with _LOCK:
        data = _load_raw()
        if any(normalize_key(f) == key for f in data["folders"]):
            return False
        data["folders"].append(canonical)
        return _save_raw(data)


def remove_folder(path: str) -> bool:
    key = normalize_key(path)
    with _LOCK:
        data = _load_raw()
        before = len(data["folders"])
        data["folders"] = [f for f in data["folders"] if normalize_key(f) != key]
        if len(data["folders"]) == before:
            return False
        return _save_raw(data)


def clear_folders() -> int:
    with _LOCK:
        data = _load_raw()
        n = len(data["folders"])
        if n:
            data["folders"] = []
            _save_raw(data)
        return n


# --------------------------------------------------------------------- 已处理记录表


def load_processed() -> Dict[str, dict]:
    """已处理记录表：{规范化路径: {path, name, size, processed_at, source, output}}。"""
    with _LOCK:
        return copy.deepcopy(_load_raw()["processed"])


def processed_keys() -> set:
    with _LOCK:
        return set(_load_raw()["processed"].keys())


def is_processed(path: str) -> bool:
    return normalize_key(path) in processed_keys()


def processed_count() -> int:
    with _LOCK:
        return len(_load_raw()["processed"])


def mark_processed(
    path: str,
    output_path: str = "",
    source: str = "auto",
    processed_at: Optional[str] = None,
) -> bool:
    """把视频标记为已处理（写入记录表）。返回是否成功保存。"""
    try:
        canonical = os.path.abspath(os.path.normpath(str(path)))
    except Exception:  # noqa: BLE001
        return False
    if not canonical:
        return False
    key = normalize_key(canonical)
    size = 0
    try:
        if os.path.isfile(canonical):
            size = os.path.getsize(canonical)
    except OSError:
        size = 0
    record = {
        "path": canonical,
        "name": os.path.basename(canonical),
        "size": size,
        "processed_at": processed_at or _now_iso(),
        "source": source,
        "output": str(output_path or ""),
    }
    with _LOCK:
        data = _load_raw()
        data["processed"][key] = record
        return _save_raw(data)


def remove_processed(path: str) -> bool:
    key = normalize_key(path)
    with _LOCK:
        data = _load_raw()
        if key not in data["processed"]:
            return False
        del data["processed"][key]
        return _save_raw(data)


def clear_processed() -> int:
    with _LOCK:
        data = _load_raw()
        n = len(data["processed"])
        if n:
            data["processed"] = {}
            _save_raw(data)
        return n
