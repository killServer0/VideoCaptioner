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
from typing import Dict, Iterable, List, Optional

from videocaptioner.core.utils.logger import setup_logger

logger = setup_logger("processed_ledger")

STATE_VERSION = 1
AUTO_BATCH_DIR_NAME = "auto_batch"
STATE_FILE_NAME = "state.json"

_LOCK = threading.RLock()


def _scanner_module():
    """延迟导入扫描模块（避免循环导入：scanner 依赖本模块的 normalize_key）。"""
    from videocaptioner.core.utils import auto_batch_scanner

    return auto_batch_scanner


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
    return {
        "version": STATE_VERSION,
        "folders": [],
        "processed": {},
        # r16：自动批量处理设置 —— 层级 0 = 无限层（默认）；后缀 None = 内置默认（视频+音频全选）
        "depth": 0,
        "extensions": None,
        # r17：读取设置面板是否折叠（None = 从没进入过页面 → 首次默认展开；True/False = 上次离开时的状态）
        "settings_collapsed": None,
        # r19：用户在任务表里「删除所选」后不再自动加入的文件（规范化路径）；
        #      以及用户「清除记录」后明确要求重新处理、不要再被旧成片自动登记拦截的文件。
        "ignored": [],
        "reprocess": [],
    }


def _normalize_key_list(value: object) -> List[str]:
    """把 state.json 里的路径列表规范化为去重后的记录表键（损坏/非字符串条目直接忽略）。"""
    out: List[str] = []
    seen = set()
    if not isinstance(value, list):
        return out
    for item in value:
        if not isinstance(item, str) or not item.strip():
            continue
        try:
            key = normalize_key(item)
        except Exception:  # noqa: BLE001
            continue
        if key in seen:
            continue
        seen.add(key)
        out.append(key)
    return out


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
    # ---- r16: depth（0 = 无限层）
    depth_raw = raw.get("depth", 0)
    try:
        depth = int(depth_raw or 0)
    except (TypeError, ValueError):
        depth = 0
    if depth < 0:
        depth = 0
    # ---- r16: extensions（None = 内置默认；显式列表（可为空）= 用户自定义，保留用户删除/新增的结果）
    ext_raw = raw.get("extensions", None)
    extensions: Optional[List[str]] = None
    if isinstance(ext_raw, list):
        extensions = _scanner_module().normalize_extensions(ext_raw)
    # ---- r17：折叠状态（只有明确的布尔值才算「进入过」；旧状态文件/缺失 → None）
    collapsed_raw = raw.get("settings_collapsed", None)
    collapsed = collapsed_raw if isinstance(collapsed_raw, bool) else None
    return {
        "version": STATE_VERSION,
        "folders": folders,
        "processed": processed,
        "depth": depth,
        "extensions": extensions,
        "settings_collapsed": collapsed,
        "ignored": _normalize_key_list(raw.get("ignored", [])),
        "reprocess": _normalize_key_list(raw.get("reprocess", [])),
    }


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
    """返回当前状态副本：{"version", "folders", "processed", "depth", "extensions"}。"""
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
        # r19：重新处理成功 → 清掉「要求重新处理」标记（之后再由旧成片自动登记拦截）
        if key in data.get("reprocess", []):
            data["reprocess"] = [k for k in data["reprocess"] if k != key]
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
        removed_keys = list(data["processed"].keys())
        n = len(removed_keys)
        if n:
            data["processed"] = {}
            # r19：清空记录 = 这些文件被明确要求重新当作未处理视频；记录下「要求重新处理」标记，
            # 否则扫描时旁边的【旧日】旧成片又会被当成「历史已处理」自动补登记，所谓重新列出永远不会发生。
            reprocess = list(data.get("reprocess", []))
            for key in removed_keys:
                if key not in reprocess:
                    reprocess.append(key)
            data["reprocess"] = reprocess
            _save_raw(data)
        return n


# --------------------------------------------------------------------- r19：忽略列表 / 要求重新处理
#
# 语义（与任务表的「删除所选」「清除所选记录」一一对应）：
#   * ignored   —— 用户在自动批量处理页把任务移出列表：之后扫描不再自动把它加回来
#                  （文件本身不删除）。点「恢复已忽略」或清除记录时解除。
#   * reprocess —— 用户明确清除了某文件的已处理记录，要求把它重新当作未处理视频：
#                  即使旁边已有【旧日】旧成片，扫描也不再把它自动登记为「已有成片」而跳过；
#                  重新处理成功后（mark_processed）自动清除该标记。


def ignored_keys() -> set:
    with _LOCK:
        return set(_load_raw().get("ignored", []))


def load_ignored() -> List[str]:
    """被移出自动列表（忽略）的文件键列表。"""
    with _LOCK:
        return list(_load_raw().get("ignored", []))


def is_ignored(path: str) -> bool:
    try:
        return normalize_key(path) in ignored_keys()
    except Exception:  # noqa: BLE001
        return False


def ignore_paths(paths: Iterable[str]) -> int:
    """把若干文件加入忽略列表（扫描时不再自动加入任务表）。返回新增数量。"""
    keys = _normalize_key_list([str(p) for p in (paths or []) if p])
    if not keys:
        return 0
    with _LOCK:
        data = _load_raw()
        existing = set(data.get("ignored", []))
        added = [k for k in keys if k not in existing]
        if not added:
            return 0
        data["ignored"] = list(data.get("ignored", [])) + added
        return len(added) if _save_raw(data) else 0


def unignore_paths(paths: Iterable[str]) -> int:
    """取消忽略若干文件。返回实际移除的条目数。"""
    keys = set(_normalize_key_list([str(p) for p in (paths or []) if p]))
    if not keys:
        return 0
    with _LOCK:
        data = _load_raw()
        before = list(data.get("ignored", []))
        after = [k for k in before if k not in keys]
        if len(after) == len(before):
            return 0
        data["ignored"] = after
        _save_raw(data)
        return len(before) - len(after)


def clear_ignored() -> int:
    with _LOCK:
        data = _load_raw()
        before = list(data.get("ignored", []))
        if before:
            data["ignored"] = []
            _save_raw(data)
        return len(before)


def reprocess_keys() -> set:
    with _LOCK:
        return set(_load_raw().get("reprocess", []))


def is_reprocess_requested(path: str) -> bool:
    try:
        return normalize_key(path) in reprocess_keys()
    except Exception:  # noqa: BLE001
        return False


def clear_processed_for(paths: Iterable[str]) -> int:
    """r19：只清除给定文件的已处理记录（任务表「清除所选记录」）。

    * 真正存在记录并被删除的条目 → 记入「要求重新处理」、同时解除忽略（之后扫描会把它重新列出）；
    * 没有记录的文件不动（不会凭空变成「要求重新处理」）。
    返回实际删除的记录条数。
    """
    keys = _normalize_key_list([str(p) for p in (paths or []) if p])
    if not keys:
        return 0
    with _LOCK:
        data = _load_raw()
        removed_keys: List[str] = []
        for key in keys:
            if key in data["processed"]:
                del data["processed"][key]
                removed_keys.append(key)
        if not removed_keys:
            return 0
        reprocess = list(data.get("reprocess", []))
        for key in removed_keys:
            if key not in reprocess:
                reprocess.append(key)
        data["reprocess"] = reprocess
        data["ignored"] = [k for k in data.get("ignored", []) if k not in set(removed_keys)]
        _save_raw(data)
        return len(removed_keys)


# --------------------------------------------------------------------- r16：扫描设置（层级 / 后缀）
#
# 两者保存在同一个 state.json 中（folders/processed 旁边），随用户数据一起由卸载程序清理。


def _normalized_depth(value: object) -> int:
    try:
        d = int(value or 0)
    except (TypeError, ValueError):
        d = 0
    if d < 0:
        d = 0
    return min(d, 99)  # 界面 SpinBox 上限 99；0 表示无限层


def load_depth() -> int:
    """往下读的子文件夹层数：0 = 无限层（默认）。"""
    with _LOCK:
        return _normalized_depth(_load_raw().get("depth", 0))


def set_depth(depth: object) -> int:
    """保存层级设置（0 = 无限层），返回规范化后实际保存的值。"""
    value = _normalized_depth(depth)
    with _LOCK:
        data = _load_raw()
        data["depth"] = value
        _save_raw(data)
        return value


def load_extensions() -> List[str]:
    """当前生效的「可识别后缀」表（小写、不带点、去重）。

    默认（未自定义过）= 内置的视频+音频后缀全集；用户删过/加过 = 保存后的那份列表。
    """
    with _LOCK:
        raw = _load_raw().get("extensions", None)
        scanner = _scanner_module()
        if isinstance(raw, list):
            return list(raw)
        return list(scanner.DEFAULT_MEDIA_EXTENSIONS)


def is_extensions_customized() -> bool:
    with _LOCK:
        return isinstance(_load_raw().get("extensions", None), list)


def save_extensions(extensions: Iterable[object]) -> List[str]:
    """保存自定义后缀表（保留顺序、规范化、去重；可为空列表），返回实际保存的列表。"""
    normalized = _scanner_module().normalize_extensions(extensions)
    with _LOCK:
        data = _load_raw()
        data["extensions"] = list(normalized)
        _save_raw(data)
        return normalized


def add_extensions(extensions: Iterable[object]) -> List[str]:
    """向当前后缀表追加（已存在的忽略），返回追加后的完整列表。"""
    current = load_extensions()
    seen = set(current)
    for ext in _scanner_module().normalize_extensions(extensions):
        if ext not in seen:
            seen.add(ext)
            current.append(ext)
    return save_extensions(current)


def remove_extensions(extensions: Iterable[object]) -> List[str]:
    """从当前后缀表删除给定后缀（不存在的忽略），返回删除后的列表。"""
    drop = set(_scanner_module().normalize_extensions(extensions))
    return save_extensions([e for e in load_extensions() if e not in drop])


def reset_extensions() -> List[str]:
    """恢复内置默认后缀表（视频+音频全部启用）。"""
    with _LOCK:
        data = _load_raw()
        data["extensions"] = None
        _save_raw(data)
    return load_extensions()


# --------------------------------------------------------------------- r17：读取设置面板折叠状态
#
# 语义（与用户需求一一对应）：
#   * 第一次进入页面（state 里还没有折叠记录，值为 None）→ 默认展开（不折叠）；
#   * 用户折叠/展开后 → 立即保存；下次进入页面（包括重启软件、重新打开软件）按上次离开时的状态：
#       True = 折叠，False = 展开；
#   * 只记录用户实际看到的最终状态（点 tab 切换 / 点「收起/展开」都会写入），不靠关闭窗口时补写。


def load_settings_collapsed() -> Optional[bool]:
    """上次离开页面时读取设置面板是否折叠；从未记录过（第一次进入）返回 None。"""
    with _LOCK:
        value = _load_raw().get("settings_collapsed", None)
        return value if isinstance(value, bool) else None


def save_settings_collapsed(collapsed: bool) -> bool:
    """保存折叠状态（True = 折叠，False = 展开）。返回是否写入成功。"""
    with _LOCK:
        data = _load_raw()
        data["settings_collapsed"] = bool(collapsed)
        return _save_raw(data)
