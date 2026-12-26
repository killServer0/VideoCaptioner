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
KIND_CLI = "cli"

# r10：单个任务在窗口期内最多自动重启 5 次（按任务 id 单独计数，不再是所有任务共用一份计数）
MAX_AUTO_RESTARTS = 5
RESTART_WINDOW_SECONDS = 600

_LOCK = threading.RLock()

# r22：应用内更新前保存的「更新后要恢复的工作」快照文件（与 journal.json 同目录）：
#   {"version": 1, "pages": [{"source": "auto"|"batch", "paths": [...], "batch_type": "全部流程"}], "at": "..."}
# 新版本首次启动时由 MainWindow._restore_pending_jobs 读取（不自动开跑，只恢复列表并提示）。
UPDATE_RESUME_FILE = "update_resume.json"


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


def _parse_stamps(stamps: object) -> list:
    out = []
    if isinstance(stamps, list):
        for stamp in stamps:
            try:
                out.append(datetime.fromisoformat(str(stamp)))
            except Exception:  # noqa: BLE001
                continue
    return out


def _window_stamps(stamps: object, cutoff: datetime) -> list:
    return [dt for dt in _parse_stamps(stamps) if dt >= cutoff]


def job_restarts(job_id: str) -> List[str]:
    """某个任务自己记录的崩溃重启时间戳列表（含窗口外的，原样返回）。"""
    with _LOCK:
        data = _load_raw()
        item = data["jobs"].get(job_id)
        if not isinstance(item, dict):
            return []
        return [str(x) for x in item.get("restarts", []) if isinstance(x, str)]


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
        resuming = bool(old and old.get("status") == "running")
        if resuming:
            # 同一任务再次开始（恢复后重新入队）：记一次尝试
            attempts += 1
        # r10：按任务保存防崩溃循环计数；同一任务续跑时保留，结束后的全新一轮从 0 开始
        restart_stamps = [str(x) for x in (old.get("restarts") or []) if isinstance(x, str)] if resuming else []
        merged_payload = dict(old.get("payload") or {}) if resuming else {}
        merged_payload.update(dict(payload or {}))
        item = {
            "id": job_id,
            "kind": kind,
            "stage": stage,
            "payload": merged_payload,
            "status": "running",
            "updated_at": now,
            "attempts": attempts,
            "created_at": str(old.get("created_at") or now),
            "restarts": restart_stamps,
        }
        data["jobs"][job_id] = item
        # r10：CLI 任务的开始/结束不改变 GUI 的「正常退出」标记（两者共用一份 journal）
        if kind != KIND_CLI:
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


def pending_jobs(kinds: Optional[list] = None) -> List[JobRecord]:
    """status == 'running' 的任务，按 updated_at 升序（最旧的先）。

    ``kinds`` 非空时只返回这些 kind（GUI 看门狗只看 single/batch，CLI 看门狗只看 cli）。
    """
    data = _load_raw()
    records = [
        _to_record(job_id, item)
        for job_id, item in data["jobs"].items()
        if isinstance(item, dict) and item.get("status") == "running"
        and (not kinds or item.get("kind") in kinds)
    ]
    records.sort(key=lambda r: r.updated_at or "")
    return records


def get_job(job_id: str) -> Optional[JobRecord]:
    """按 id 读取单条任务记录（不论状态）；不存在返回 None。"""
    data = _load_raw()
    item = data["jobs"].get(job_id)
    if not isinstance(item, dict):
        return None
    return _to_record(job_id, item)


def reset_all_running_jobs(status: str = "failed", kinds: Optional[list] = None) -> int:
    """把所有 running 任务改成指定状态（退出时清理孤儿）。返回改动条数。

    r10：``kinds`` 非空时只改这些 kind（GUI 托盘退出只清 GUI 的 single/batch，不碰 CLI 任务）。
    """
    with _LOCK:
        data = _load_raw()
        changed = 0
        now = _now()
        for item in data["jobs"].values():
            if isinstance(item, dict) and item.get("status") == "running":
                if kinds and item.get("kind") not in kinds:
                    continue
                item["status"] = status
                item["updated_at"] = now
                changed += 1
        if changed:
            _save_raw(data)
        return changed


def reset_job(job_id: str, status: str = "cancelled") -> None:
    finish_job(job_id, status)


# ---------------- r22：更新后恢复处理（应用内更新退出前写快照，新版本启动后读回） ----------------


def update_resume_path() -> Path:
    from videocaptioner.config import APPDATA_PATH

    return Path(APPDATA_PATH) / "jobs" / UPDATE_RESUME_FILE


def save_update_resume(pages: list, source: str = "", paths: Optional[List[str]] = None, batch_type: str = "") -> bool:
    """应用内更新退出前调用：记下更新前哪些媒体还没处理完（批量页/自动批量页的等待中、处理中、已暂停任务）。

    ``pages`` 是 ``[{"source": "batch"|"auto", "paths": [...], "batch_type": "..."}]``（也接受旧的
    单页调用 ``save_update_resume(source=..., paths=..., batch_type=...)``）。写入 ``jobs/update_resume.json``
    （原子写）。返回是否写入成功；没有任何路径时不写并返回 False。
    """
    raw_pages = list(pages or [])
    if source or paths:
        raw_pages.append({"source": source or "batch", "paths": list(paths or []), "batch_type": batch_type})
    clean_pages = []
    for page in raw_pages:
        if not isinstance(page, dict):
            continue
        clean_paths = []
        for p in page.get("paths") or []:
            s = str(p or "").strip()
            if s and s not in clean_paths:
                clean_paths.append(s)
        if clean_paths:
            clean_pages.append(
                {
                    "source": str(page.get("source") or "batch"),
                    "paths": clean_paths,
                    "batch_type": str(page.get("batch_type") or ""),
                }
            )
    if not clean_pages:
        return False
    payload = {
        "version": 1,
        "pages": clean_pages,
        "at": _now(),
    }
    path = update_resume_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.parent / f".update_resume-{uuid.uuid4().hex[:8]}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("写入更新恢复快照失败：%s (%s)", path, e)
        return False


def load_update_resume() -> Optional[dict]:
    """读取更新恢复快照（没有/损坏/格式不对返回 None；不删除文件，由调用方 consume）。"""
    path = update_resume_path()
    try:
        if not path.exists():
            return None
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return None
        pages = raw.get("pages")
        clean_pages = []
        if isinstance(pages, list):
            for page in pages:
                if not isinstance(page, dict):
                    continue
                paths = [str(p).strip() for p in (page.get("paths") or []) if isinstance(p, str) and p.strip()]
                if paths:
                    clean_pages.append(
                        {
                            "source": str(page.get("source") or "batch"),
                            "paths": paths,
                            "batch_type": str(page.get("batch_type") or ""),
                        }
                    )
        if not clean_pages:
            return None
        return {
            "version": int(raw.get("version") or 1),
            "pages": clean_pages,
            "total": sum(len(p["paths"]) for p in clean_pages),
            "at": str(raw.get("at") or ""),
        }
    except Exception as e:  # noqa: BLE001
        logger.warning("读取更新恢复快照失败，忽略：%s (%s)", path, e)
        return None


def clear_update_resume() -> None:
    """消费掉更新恢复快照（恢复完成后调用）。文件不存在时静默返回。"""
    path = update_resume_path()
    try:
        if path.exists():
            path.unlink()
    except Exception as e:  # noqa: BLE001
        logger.warning("清除更新恢复快照失败：%s (%s)", path, e)


# ---------------- 崩溃重启防抖 ----------------


def register_restart_attempt(window_seconds: int = RESTART_WINDOW_SECONDS, job_id: Optional[str] = None) -> int:
    """记录一次崩溃重启尝试，返回窗口期内该任务的尝试次数（含本次）。

    r10：``job_id`` 给定时按任务单独记在 ``jobs[job_id]["restarts"]``（同时仍写入全局
    ``restarts`` 审计列表，仅作记录，不再用于判断）；不给 ``job_id`` 时沿用旧的全局计数。
    """
    now = datetime.now()
    cutoff = now - timedelta(seconds=window_seconds)
    now_text = now.isoformat(timespec="seconds")
    with _LOCK:
        data = _load_raw()
        kept = []
        for stamp in data.get("restarts", []):
            try:
                if datetime.fromisoformat(stamp) >= cutoff:
                    kept.append(stamp)
            except Exception:  # noqa: BLE001
                continue
        kept.append(now_text)
        data["restarts"] = kept
        if job_id:
            item = data["jobs"].get(job_id)
            if not isinstance(item, dict):
                _save_raw(data)
                return 0
            job_kept = [dt.isoformat(timespec="seconds") for dt in _window_stamps(item.get("restarts"), cutoff)]
            job_kept.append(now_text)
            item["restarts"] = job_kept
            _save_raw(data)
            return len(job_kept)
        _save_raw(data)
        return len(kept)


def should_auto_restart(
    max_attempts: int = MAX_AUTO_RESTARTS,
    window_seconds: int = RESTART_WINDOW_SECONDS,
    job_id: Optional[str] = None,
) -> bool:
    """窗口期内该任务的崩溃重启次数 < max_attempts 才允许再自动重启（防止崩溃循环）。

    r10：默认每个任务最多 5 次；传 ``job_id`` 时只看该任务自己的计数。不传 ``job_id``
    保持旧的全局计数（兼容旧调用/测试）。
    """
    now = datetime.now()
    cutoff = now - timedelta(seconds=window_seconds)
    data = _load_raw()
    if job_id:
        item = data["jobs"].get(job_id)
        if not isinstance(item, dict):
            return True
        count = len(_window_stamps(item.get("restarts"), cutoff))
    else:
        count = len(_window_stamps(data.get("restarts"), cutoff))
    return count < max_attempts


def record_from_dict(item: dict) -> JobRecord:  # pragma: no cover - 兼容辅助
    return _to_record(str(item.get("id") or ""), item)


def to_dict(record: JobRecord) -> dict:  # pragma: no cover - 兼容辅助
    return asdict(record)
