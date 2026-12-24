"""r7：任务日志（用于崩溃后自动续跑）。

把“正在进行的任务”持久化到 ``APPDATA_PATH/jobs/journal.json``：每个任务记录 kind
(single / batch)、当前 stage、续跑所需的 payload。应用异常退出（崩溃）后下次启动：
  * ``was_clean_exit()`` 为 False 且存在 ``pending_jobs()`` → 主窗口按阶段把任务重新入队续跑；
  * 应用正常退出（托盘退出 / 冒烟退出）→ ``mark_clean_exit()``，下次启动不再重试。

写入是原子的（同目录临时文件 + os.replace），所有 I/O 异常只记日志不抛出。
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

from videocaptioner.core.utils.logger import setup_logger

logger = setup_logger("job_journal")

JOURNAL_VERSION = 1
STAGE_TRANSCRIBE = "transcribe"
STAGE_SUBTITLE = "subtitle"
STAGE_SYNTHESIS = "synthesis"
KIND_SINGLE = "single"
KIND_BATCH = "batch"

_LOCK = threading.RLock()


@dataclass
class JobRecord:
    id: str
    kind: str
    stage: str
    payload: Dict = field(default_factory=dict)
    status: str = "running"
    updated_at: str = ""
    attempts: int = 0
    created_at: str = ""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def journal_path() -> Path:
    """任务日志位置（每次读取 APPDATA_PATH，便于测试替换 config.APPDATA_PATH）。"""
    from videocaptioner.config import APPDATA_PATH

    return Path(APPDATA_PATH) / "jobs" / "journal.json"


def _empty() -> dict:
    return {
        "version": JOURNAL_VERSION,
        "jobs": {},
        "clean_exit": True,
        "restarts": [],
    }


def _normalize(raw: object) -> dict:
    if not isinstance(raw, dict):
        return _empty()
    jobs = raw.get("jobs")
    if not isinstance(jobs, dict):
        jobs = {}
    restarts = raw.get("restarts")
    if not isinstance(restarts, list):
        restarts = []
    return {
        "version": JOURNAL_VERSION,
        "jobs": {str(k): v for k, v in jobs.items() if isinstance(v, dict)},
        "clean_exit": bool(raw.get("clean_exit", True)),
        "restarts": [str(x) for x in restarts],
    }


def _load_raw() -> dict:
    path = journal_path()
    try:
        if not path.exists():
            return _empty()
        with open(path, encoding="utf-8") as f:
            return _normalize(json.load(f))
    except Exception as e:  # noqa: BLE001 - 损坏的日志当空处理
        logger.warning("读取任务日志失败，按空日志处理：%s (%s)", path, e)
        return _empty()


def _save_raw(data: dict) -> None:
    path = journal_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.parent / f".journal-{uuid.uuid4().hex[:8]}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception as e:  # noqa: BLE001
        logger.warning("写入任务日志失败：%s (%s)", path, e)


def _to_record(job_id: str, item: dict) -> JobRecord:
    return JobRecord(
        id=str(item.get("id") or job_id),
        kind=str(item.get("kind") or ""),
        stage=str(item.get("stage") or ""),
        payload=item.get("payload") if isinstance(item.get("payload"), dict) else {},
        status=str(item.get("status") or "running"),
        updated_at=str(item.get("updated_at") or ""),
        attempts=int(item.get("attempts") or 0),
        created_at=str(item.get("created_at") or ""),
    )


def load_journal() -> dict:
    """返回原始结构（jobs 是 dict：id -> dict）。"""
    with _LOCK:
        return _load_raw()


def begin_job(job_id: str, kind: str, stage: str, payload: Optional[dict] = None) -> JobRecord:
    """开始（或重置）一个任务：status=running，attempts 保留/递增。"""
    now = _now()
    with _LOCK:
        data = _load_raw()
        old = data["jobs"].get(job_id) if isinstance(data["jobs"].get(job_id), dict) else {}
        attempts = int(old.get("attempts") or 0)
        if old and old.get("status") == "running":
            # 同一任务再次开始（恢复后重新入队）：记一次尝试
            attempts += 1
        item = {
            "id": job_id,
            "kind": kind,
            "stage": stage,
            "payload": dict(payload or {}),
            "status": "running",
            "updated_at": now,
            "attempts": attempts,
            "created_at": str(old.get("created_at") or now),
        }
        data["jobs"][job_id] = item
        data["clean_exit"] = False
        _save_raw(data)
        return _to_record(job_id, item)


def update_job(
    job_id: str,
    stage: Optional[str] = None,
    payload: Optional[dict] = None,
) -> None:
    """推进阶段 / 合并 payload（payload 为整体替换）。任务不存在时忽略。"""
    with _LOCK:
        data = _load_raw()
        item = data["jobs"].get(job_id)
        if not isinstance(item, dict):
            return
        if stage is not None:
            item["stage"] = stage
        if payload is not None:
            merged = dict(item.get("payload") or {})
            merged.update(payload)
            item["payload"] = merged
        item["updated_at"] = _now()
        _save_raw(data)


def finish_job(job_id: str, status: str = "done") -> None:
    """结束一个任务（done / failed / cancelled）。记录保留在日志里便于排查，不再算 pending。"""
    with _LOCK:
        data = _load_raw()
        item = data["jobs"].get(job_id)
        if not isinstance(item, dict):
            return
        item["status"] = status
        item["updated_at"] = _now()
        _save_raw(data)


def mark_clean_exit() -> None:
    """应用正常退出时调用。"""
    with _LOCK:
        data = _load_raw()
        if data.get("clean_exit") is True:
            return
        data["clean_exit"] = True
        _save_raw(data)


def mark_app_start() -> None:
    """应用启动时调用：clean_exit=False（异常退出时保持 False）。"""
    with _LOCK:
        data = _load_raw()
        data["clean_exit"] = False
        _save_raw(data)


def was_clean_exit() -> bool:
    return bool(_load_raw().get("clean_exit", True))


def pending_jobs() -> List[JobRecord]:
    """status == 'running' 的任务，按 updated_at 升序（最旧的先）。"""
    data = _load_raw()
    records = [
        _to_record(job_id, item)
        for job_id, item in data["jobs"].items()
        if isinstance(item, dict) and item.get("status") == "running"
    ]
    records.sort(key=lambda r: r.updated_at or "")
    return records


def reset_all_running_jobs(status: str = "failed") -> int:
    """把所有 running 任务改成指定状态（退出时清理孤儿）。返回改动条数。"""
    with _LOCK:
        data = _load_raw()
        changed = 0
        now = _now()
        for item in data["jobs"].values():
            if isinstance(item, dict) and item.get("status") == "running":
                item["status"] = status
                item["updated_at"] = now
                changed += 1
        if changed:
            _save_raw(data)
        return changed


def reset_job(job_id: str, status: str = "cancelled") -> None:
    finish_job(job_id, status)


# ---------------- 崩溃重启防抖 ----------------


def register_restart_attempt(window_seconds: int = 600) -> int:
    """记录一次崩溃重启尝试，返回窗口期内的尝试次数（含本次）。"""
    now = datetime.now()
    cutoff = now - timedelta(seconds=window_seconds)
    with _LOCK:
        data = _load_raw()
        kept = []
        for stamp in data.get("restarts", []):
            try:
                if datetime.fromisoformat(stamp) >= cutoff:
                    kept.append(stamp)
            except Exception:  # noqa: BLE001
                continue
        kept.append(now.isoformat(timespec="seconds"))
        data["restarts"] = kept
        _save_raw(data)
        return len(kept)


def should_auto_restart(max_attempts: int = 3, window_seconds: int = 600) -> bool:
    """窗口期内已记录的崩溃重启次数 < max_attempts 才允许再自动重启（防止崩溃循环）。"""
    now = datetime.now()
    cutoff = now - timedelta(seconds=window_seconds)
    data = _load_raw()
    count = 0
    for stamp in data.get("restarts", []):
        try:
            if datetime.fromisoformat(stamp) >= cutoff:
                count += 1
        except Exception:  # noqa: BLE001
            continue
    return count < max_attempts


def record_from_dict(item: dict) -> JobRecord:  # pragma: no cover - 兼容辅助
    return _to_record(str(item.get("id") or ""), item)


def to_dict(record: JobRecord) -> dict:  # pragma: no cover - 兼容辅助
    return asdict(record)
