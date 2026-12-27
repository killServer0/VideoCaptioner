"""后台工作线程：把媒体流水线的多条链接跑起来（纯 Python threading，不依赖 Qt，便于测试）。

调度约定（docs/decisions-media-pipeline.md 结论 10）：
* 每条链接一条串行流水线（下载 → 解压 → 字幕 → AV1）；
* **下载并发 ≤ 2**（同一时刻最多 2 条在「下载/解压」阶段）；
* **编码并发 = 1**（AV1 编码是重活，串行排队；用全局锁实现）；
* 解压码弹窗：后台线程调用 ``ask_password_callback(path, header_enc)``，由 UI 提供的
  回调负责阻塞等待用户输入（在工作线程外弹 dialog），返回 str | None。

事件以 dict 形式通过 ``emit(event: dict)`` 抛给 UI（或测试收集）：
  {"type": "task_update", "id": ..., "status": ..., "progress": int, "message": ..., ...}
  {"type": "task_log", "id": ..., "line": ...}
  {"type": "task_done", "id": ..., "ok": bool, "result": {...}}
"""

from __future__ import annotations

import threading
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

from ..utils.logger import setup_logger
from .link_parse import ParsedLink
from .models import ErrorKind, PipelineError, PipelineSettings, PipelineStatus
from .netdisk import DownloadChain, default_chain
from .pipeline import PipelineCallbacks, PipelineResult, run_pipeline

logger = setup_logger("media_pipeline.task_runner")

DOWNLOAD_CONCURRENCY = 2
ENCODE_CONCURRENCY = 1


@dataclass
class TaskState:
    id: str
    link: ParsedLink
    settings: PipelineSettings
    status: PipelineStatus = PipelineStatus.WAITING
    progress: int = 0
    message: str = ""
    error: str = ""
    result: Optional[dict] = None
    created_at: float = field(default_factory=time.time)


class PipelineRunner:
    """多任务流水线调度器。start() 后各任务在线程池里跑；stop() 协作取消。"""

    def __init__(
        self,
        settings: PipelineSettings,
        *,
        chains: Optional[Dict[str, DownloadChain]] = None,
        emit: Optional[Callable[[dict], None]] = None,
        ask_password_callback: Optional[Callable[[str, str, bool], Optional[str]]] = None,
        download_sem: Optional[threading.Semaphore] = None,
        encode_sem: Optional[threading.Semaphore] = None,
        discover_fn=None,
        subtitle_fn=None,
        encode_fn=None,
        open_dir_fn=None,
        open_file_fn=None,
        probe_fn=None,
    ):
        self.settings = settings
        self.chains = chains or {}
        self.emit = emit or (lambda ev: None)
        self.ask_password_callback = ask_password_callback or (lambda task_id, path, header_enc: None)
        self.download_sem = download_sem or threading.Semaphore(DOWNLOAD_CONCURRENCY)
        self.encode_sem = encode_sem or threading.Semaphore(ENCODE_CONCURRENCY)
        self._discover_fn = discover_fn
        self._subtitle_fn = subtitle_fn
        self._encode_fn = encode_fn
        self._open_dir_fn = open_dir_fn
        self._open_file_fn = open_file_fn
        self._probe_fn = probe_fn
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self.tasks: Dict[str, TaskState] = {}
        self._threads: List[threading.Thread] = []
        self._done = threading.Event()
        self._done.set()
        self._remaining = 0

    # ---- 构造任务 ----
    def add(self, task_id: str, link: ParsedLink, settings: Optional[PipelineSettings] = None) -> TaskState:
        st = TaskState(id=task_id, link=link, settings=settings or self.settings)
        with self._lock:
            self.tasks[task_id] = st
        return st

    def _chain_for(self, netdisk_value: str) -> DownloadChain:
        if netdisk_value in self.chains:
            return self.chains[netdisk_value]
        # 延迟构造（需要读 secrets / 找 bdpan）；失败由调用方捕获
        from .models import Netdisk

        nd = Netdisk(netdisk_value)
        chain = default_chain(nd, self.settings.download_method)
        self.chains[netdisk_value] = chain
        return chain

    # ---- 启动/停止 ----
    def start(self) -> None:
        with self._lock:
            items = list(self.tasks.items())
            self._remaining = len(items)
        if not items:
            self._done.set()
            return
        self._done.clear()
        for task_id, st in items:
            t = threading.Thread(target=self._run_guarded, args=(st,), name=f"media-pipeline-{task_id}", daemon=True)
            self._threads.append(t)
            t.start()

    def _run_guarded(self, st: TaskState) -> None:
        try:
            self._run_one(st)
        finally:
            with self._lock:
                self._remaining = max(0, self._remaining - 1)
                if self._remaining == 0:
                    self._done.set()

    def stop(self) -> None:
        self._stop.set()

    def join(self, timeout: Optional[float] = None) -> bool:
        """等待全部任务结束；返回 True 表示已全部结束。"""
        return self._done.wait(timeout)

    @property
    def running(self) -> bool:
        return not self._done.is_set()

    def _update(self, st: TaskState, status: Optional[PipelineStatus] = None, progress: Optional[int] = None, message: Optional[str] = None, **extra) -> None:
        if status is not None:
            st.status = status
        if progress is not None:
            st.progress = max(0, min(100, int(progress)))
        if message is not None:
            st.message = message
        ev = {"type": "task_update", "id": st.id, "status": st.status, "progress": st.progress, "message": st.message}
        ev.update(extra)
        self.emit(ev)

    def _log(self, st: TaskState, line: str) -> None:
        logger.info("[%s] %s", st.id, line)
        self.emit({"type": "task_log", "id": st.id, "line": line})

    # ---- 单个任务 ----
    def _run_one(self, st: TaskState) -> None:
        try:
            chain = self._chain_for(st.link.netdisk.value)
        except PipelineError as exc:
            self._finish_fail(st, exc.message, exc.kind)
            return
        except Exception as exc:  # noqa: BLE001
            self._finish_fail(st, f"初始化下载器失败：{exc}", ErrorKind.FAILED)
            return

        # 下载信号量只包住 pipeline 的下载段：用回调切换？简单起见：把信号量交给 pipeline 的 callbacks
        # 实际 pipeline 内部无排队；这里用「下载阶段之前 acquire，downloaded 事件后 release」。
        got_download_slot = False

        def on_status(status: PipelineStatus, msg: str) -> None:
            nonlocal got_download_slot
            if status == PipelineStatus.DOWNLOADING:
                self.download_sem.acquire()
                got_download_slot = True
            self._update(st, status=status, message=msg)

        def on_progress(pct: int, msg: str) -> None:
            self._update(st, progress=pct, message=msg or st.message)

        def on_log(line: str) -> None:
            self._log(st, line)

        def ask_password(path: Path, header_enc: bool) -> Optional[str]:
            return self.ask_password_callback(st.id, str(path), header_enc)

        def on_stage(stage: str, info: dict) -> None:
            nonlocal got_download_slot
            if stage == "downloaded" and got_download_slot:
                got_download_slot = False
                try:
                    self.download_sem.release()
                except ValueError:
                    pass
            self.emit({"type": "task_stage", "id": st.id, "stage": stage, "info": info})

        callbacks = PipelineCallbacks(on_status=on_status, on_progress=on_progress, on_log=on_log, ask_password=ask_password, on_stage=on_stage)
        # 编码并发 = 1：无论用的是默认 encode_to_av1 还是注入的 mock，都套上全局编码信号量
        from . import media as _media_mod

        orig_encode = self._encode_fn or _media_mod.encode_to_av1

        def gated_encode(*a, **kw):
            with self.encode_sem:
                return orig_encode(*a, **kw)

        kwargs: dict = {"encode_fn": gated_encode}
        if self._probe_fn is not None:
            kwargs["probe_fn"] = self._probe_fn
        if self._discover_fn is not None:
            kwargs["discover_fn"] = self._discover_fn
        if self._subtitle_fn is not None:
            kwargs["subtitle_fn"] = self._subtitle_fn
        if self._open_dir_fn is not None:
            kwargs["open_dir_fn"] = self._open_dir_fn
        if self._open_file_fn is not None:
            kwargs["open_file_fn"] = self._open_file_fn
        try:
            self._update(st, status=PipelineStatus.WAITING, progress=0, message="等待下载…")
            result: PipelineResult = run_pipeline(st.link, st.settings, chain, callbacks, self._stop, **kwargs)
            st.result = {
                "link_dir": result.link_dir,
                "downloaded": result.downloaded,
                "videos": result.videos,
                "subtitles": [s.__dict__ for s in result.subtitles],
                "outputs": [o.__dict__ for o in result.outputs],
                "message": result.message,
            }
            self._update(st, status=PipelineStatus.COMPLETED, progress=100, message="全部完成" if result.videos else "没有找到视频")
            self.emit({"type": "task_done", "id": st.id, "ok": True, "result": st.result})
        except PipelineError as exc:
            if exc.message == "已取消" or self._stop.is_set():
                self._update(st, status=PipelineStatus.CANCELLED, message="已取消")
                self.emit({"type": "task_done", "id": st.id, "ok": False, "cancelled": True})
            else:
                self._finish_fail(st, exc.message, exc.kind)
        except Exception as exc:  # noqa: BLE001
            logger.exception("[%s] 流水线异常", st.id)
            self._finish_fail(st, f"未预期错误：{exc}", ErrorKind.FAILED, tb=traceback.format_exc(limit=4))
        finally:
            if got_download_slot:
                try:
                    self.download_sem.release()
                except ValueError:
                    pass

    def _finish_fail(self, st: TaskState, message: str, kind: ErrorKind = ErrorKind.FAILED, tb: str = "") -> None:
        st.error = message
        self._update(st, status=PipelineStatus.FAILED, message=message, error_kind=kind.value)
        self.emit({"type": "task_done", "id": st.id, "ok": False, "error": message, "error_kind": kind.value, "tb": tb})
