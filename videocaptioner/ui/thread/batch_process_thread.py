"""批量处理调度器。

设计要点（r6，为了真正支持多任务并发且不互相踩）：

* ``run()`` 里跑自己的事件循环（``QTimer`` 轮询 + ``exec_()``），不再用 ``sleep`` 轮询。
* 工作线程（转录/字幕/合成）通过 ``partial(self._xxx, batch_task)`` 连到调度器时，接收者其实是
  **工作线程自己**（functools.partial 不是 QObject），槽会在工作线程里执行，调度器 QThread 不跑
  事件循环时这些信号根本不会被派发（实测：进度条不动、任务卡在“处理中”）。现在每个任务有一个
  ``_TaskBridge(QObject)``，桥是纯 C++ 派生类、亲和在调度器线程，槽用 ``@pyqtSlot`` 声明，
  信号以队列连接进入调度器事件循环，全部状态变化只在调度器线程里发生。
* 状态机：每个任务在任一时刻最多一个工作线程（转录 → 字幕 → 合成、或单步），
  ``RUNNING`` 的任务数 < 并发上限才派发新任务；失败/取消/完成后立刻让位，不会死等。
* 运行中调低并发不会杀掉已在跑的任务，只是不再派发新任务。
* 取消是协作式的（见 ``core/utils/cancel.py``）：只设本任务的 ``threading.Event``，
  不 terminate()、不动别的任务，也不用清空队列来“停一个任务”。
"""

import os
import threading
import time
from typing import Dict, List, Optional

from PyQt5.QtCore import QObject, QThread, QTimer, pyqtSignal, pyqtSlot

from videocaptioner.core.entities import (
    BatchTaskStatus,
    BatchTaskType,
    TranscribeTask,
)
from videocaptioner.core.utils import job_journal, task_retry
from videocaptioner.core.utils.cancel import TaskCancelledError
from videocaptioner.core.utils.logger import setup_logger
from videocaptioner.ui.task_factory import TaskFactory
from videocaptioner.ui.thread.subtitle_thread import SubtitleThread
from videocaptioner.ui.thread.transcript_thread import TranscriptThread
from videocaptioner.ui.thread.video_synthesis_thread import VideoSynthesisThread

logger = setup_logger("batch_process_thread")

# 批量处理并发上限（设置项与调度器共用）
MIN_CONCURRENCY = 1
MAX_CONCURRENCY = 16
# 取消后等待工作线程自行退出的时间，超时才兜底 terminate()
CANCEL_GRACE_SECONDS = 15.0
# 调度轮询间隔（毫秒）
TICK_INTERVAL_MS = 100


def clamp_concurrency(value, default: int = 1) -> int:
    """把任意输入收敛到 [MIN_CONCURRENCY, MAX_CONCURRENCY]。"""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return max(MIN_CONCURRENCY, min(MAX_CONCURRENCY, n))


class BatchTask:
    def __init__(self, file_path: str, task_type: BatchTaskType):
        self.file_path = file_path
        self.task_type = task_type
        self.status = BatchTaskStatus.WAITING
        self.progress = 0
        self.error_message = ""
        self.current_thread: Optional[QThread] = None
        # 协作式取消标志：工作线程在每个检查点看到它就抛 TaskCancelledError
        self.cancel_event = threading.Event()
        self.cancel_requested_at: Optional[float] = None
        # r7 崩溃续跑：从任务日志恢复时记录上次进行到哪一步及中间产物路径；
        # 正常新建的任务这两个字段为空（从头跑）。
        self.resume_stage: str = ""
        self.resume_payload: dict = {}
        # r13：普通报错自动重试（与崩溃重启是两套独立机制；崩溃重启计数在 job_journal 里）。
        self.max_retries: int = task_retry.MAX_TASK_RETRIES
        self.retries_used: int = 0
        self.retry_pending: bool = False
        self.last_retry_message: str = ""
        # 流水线阶段产物（重试时从失败的那个阶段继续，而不是重跑已经成功的阶段）
        self.transcribe_output: str = ""
        self.subtitle_output: str = ""
        # r15：任务成功完成后的最终输出文件（写入「已处理视频记录表」时一并记录）
        self.last_output_path: str = ""
        # r18：暂停。pause_requested=True 表示本次 cancel_event 是「暂停」而不是「取消」；
        # 恢复后重新入队时清空（从头跑）。
        self.pause_requested: bool = False

    def is_running(self) -> bool:
        return self.status == BatchTaskStatus.RUNNING

    def __repr__(self) -> str:
        return f"BatchTask({self.file_path!r}, {self.task_type}, {self.status})"


class _TaskBridge(QObject):
    """调度器线程内的信号桥：把某个任务的工作线程信号转交给调度器槽函数。"""

    def __init__(self, scheduler: "BatchProcessThread", batch_task: BatchTask):
        super().__init__()
        self.scheduler = scheduler
        self.batch_task = batch_task

    @pyqtSlot(int, str)
    def on_progress(self, progress: int, message: str) -> None:
        self.scheduler._on_worker_progress(self.batch_task, progress, message)

    @pyqtSlot(str)
    def on_error(self, error: str) -> None:
        self.scheduler._on_worker_error(self.batch_task, error)

    @pyqtSlot(object)
    def on_transcribe_finished(self, task) -> None:
        self.scheduler._on_transcribe_finished(self.batch_task, task)

    @pyqtSlot(str, str)
    def on_subtitle_finished(self, video_path: str, subtitle_path: str) -> None:
        self.scheduler._on_subtitle_finished(self.batch_task, video_path, subtitle_path)

    @pyqtSlot(object)
    def on_synthesis_finished(self, task) -> None:
        self.scheduler._on_synthesis_finished(self.batch_task, task)


class BatchProcessThread(QThread):
    # 信号定义
    task_progress = pyqtSignal(str, int, str)  # file_path, progress, status
    task_error = pyqtSignal(str, str)  # file_path, error_message
    task_completed = pyqtSignal(str)  # file_path
    task_cancelled = pyqtSignal(str)  # file_path
    task_paused = pyqtSignal(str)  # r18: file_path —— 任务已暂停（线程已停止，可被恢复）
    pause_changed = pyqtSignal(bool)  # r18: True=已暂停（调度器不再派发新任务）；False=已恢复
    concurrency_changed = pyqtSignal(int)  # 生效中的并发数
    # r22：处理状态变化（有任务正在跑 ⇄ 没有任务在跑/全部停下）——供任务栏托盘菜单「开始/暂停」切换文字
    processing_active = pyqtSignal(bool)

    def __init__(self):
        super().__init__()
        self.current_tasks: Dict[str, BatchTask] = {}
        self._pending: List[BatchTask] = []
        self._bridges: Dict[str, _TaskBridge] = {}
        self.threads: List[QThread] = []  # 保留引用，防止工作线程被 GC
        self._lock = threading.RLock()
        self._starting = False
        self._timer: Optional[QTimer] = None
        self.factory = TaskFactory()
        self.is_running = False
        self._quitting = False
        # 崩溃续跑日志开关：只有主程序（BatchProcessInterface）开启；
        # 单独构造调度器的单元测试/脚本不写用户任务日志。
        self._journal_enabled = False
        self.max_concurrent_tasks = self._read_concurrency_from_settings()
        self._cancel_grace = CANCEL_GRACE_SECONDS
        # r13：报错重试队列 [(ready_at_monotonic, task)] 与重试间隔（测试可把间隔调小）
        self._retry_queue: List[tuple] = []
        self._retry_delay = float(task_retry.TASK_RETRY_DELAY_SECONDS)
        # r15：成功后是否写入「已处理视频记录表」以及来源标记（GUI 页面开启；单元测试默认关闭）
        self._ledger_enabled = False
        self._ledger_source = "batch"
        # r18：暂停。暂停不取消、不丢任务：运行中的任务发协作取消让线程尽快退出（不计失败/不写失败日志），
        # 线程退出后状态记为 PAUSED；等待中的任务原地保持 WAITING 但不再被派发。
        # 恢复后：PAUSED 任务重新放回等待队列（从头/无残留状态），调度器继续派发。
        self._paused = False
        self._pausing = False  # 正在暂停过程中（等待运行中的线程停下来）
        self._pausing_tasks: List[BatchTask] = []  # 正在等待退出的暂停任务（区别于用户取消）
        self._active_reported: bool = False  # r22：上次 emit 给界面的 processing_active 值

    def enable_ledger(self, enabled: bool = True, source: str = "batch") -> None:
        """打开/关闭成功任务写入已处理视频记录表，并设置来源标记（batch / auto）。"""
        self._ledger_enabled = bool(enabled)
        self._ledger_source = str(source or "batch")

    # ---------------- 任务日志（崩溃续跑） ----------------

    def enable_journal(self, enabled: bool = True) -> None:
        """打开/关闭任务日志持久化（BatchProcessInterface 创建时打开）。"""
        self._journal_enabled = enabled

    @staticmethod
    def _journal_id(batch_task: BatchTask) -> str:
        return f"batch:{batch_task.task_type.value}:{batch_task.file_path}"

    @staticmethod
    def _journal_base_payload(batch_task: BatchTask) -> dict:
        return {
            "file_path": batch_task.file_path,
            "task_type": batch_task.task_type.value,
        }

    def _journal_begin(self, batch_task: BatchTask) -> None:
        if not self._journal_enabled:
            return
        try:
            stage = getattr(batch_task, "resume_stage", "") or (
                job_journal.STAGE_SUBTITLE
                if batch_task.task_type == BatchTaskType.SUBTITLE
                else job_journal.STAGE_TRANSCRIBE
            )
            payload = self._journal_base_payload(batch_task)
            resume_payload = getattr(batch_task, "resume_payload", None)
            if stage != job_journal.STAGE_TRANSCRIBE and isinstance(resume_payload, dict):
                payload.update(resume_payload)
            job_journal.begin_job(
                self._journal_id(batch_task), job_journal.KIND_BATCH, stage, payload
            )
        except Exception:  # noqa: BLE001 - 日志失败不能影响任务本身
            logger.exception("写入批量任务日志失败: %s", batch_task.file_path)

    def _journal_update(self, batch_task: BatchTask, stage: str, **extra) -> None:
        if not self._journal_enabled:
            return
        try:
            payload = self._journal_base_payload(batch_task)
            payload.update({k: v for k, v in extra.items() if v is not None})
            job_journal.update_job(self._journal_id(batch_task), stage=stage, payload=payload)
        except Exception:  # noqa: BLE001
            logger.exception("更新批量任务日志失败: %s", batch_task.file_path)

    def _journal_finish(self, batch_task: BatchTask, status: BatchTaskStatus) -> None:
        if not self._journal_enabled:
            return
        try:
            final = {
                BatchTaskStatus.COMPLETED: "done",
                BatchTaskStatus.FAILED: "failed",
                BatchTaskStatus.CANCELLED: "cancelled",
            }.get(status, "failed")
            job_journal.finish_job(self._journal_id(batch_task), final)
        except Exception:  # noqa: BLE001
            logger.exception("结束批量任务日志失败: %s", batch_task.file_path)

    # ---------------- 配置 ----------------

    @staticmethod
    def _read_concurrency_from_settings() -> int:
        try:
            from videocaptioner.ui.common.config import cfg

            return clamp_concurrency(cfg.batch_max_concurrent.value)
        except Exception:
            return MIN_CONCURRENCY

    def set_max_concurrent_tasks(self, n: int) -> None:
        """运行时调整并发数（1..MAX_CONCURRENCY）；调低不会中断已在跑的任务。"""
        value = clamp_concurrency(n, self.max_concurrent_tasks)
        if value == self.max_concurrent_tasks:
            return
        self.max_concurrent_tasks = value
        logger.info("批量处理并发数：%d（当前运行 %d 个）", value, self._running_count())
        self.concurrency_changed.emit(value)

    # ---------------- 任务入队 ----------------

    def add_task(self, task: BatchTask):
        # 每次加入任务时刷新一次设置（用户在设置页改完不必重启批量处理页）
        self.set_max_concurrent_tasks(self._read_concurrency_from_settings())
        with self._lock:
            if task.file_path in self.current_tasks:
                existing = self.current_tasks[task.file_path]
                if existing.status in (
                    BatchTaskStatus.RUNNING,
                    BatchTaskStatus.WAITING,
                ):
                    logger.info("任务已在队列中，忽略重复添加：%s", task.file_path)
                    return
            task.status = BatchTaskStatus.WAITING
            task.progress = 0
            task.error_message = ""
            task.cancel_event = threading.Event()
            task.cancel_requested_at = None
            task.pause_requested = False
            task.error_message = ""
            task._pause_thread_stopped_at = None  # type: ignore[attr-defined]
            # 若是重跑（旧任务已结束），换一个绑定到新任务的信号桥
            self._bridges.pop(task.file_path, None)
            self.current_tasks[task.file_path] = task
            self._pending.append(task)
        self._journal_begin(task)
        self._ensure_started()

    def _ensure_started(self) -> None:
        """确保调度线程在跑（只在从“未运行”到“运行”时 start 一次）。"""
        with self._lock:
            if self.isRunning() or self._starting:
                return
            if self._quitting:
                # 上一次 stop_all 的退出还没收尾：等它真正结束后再启动
                self.wait(5000)
                self._quitting = False
            self._starting = True
            self.is_running = True
        self.start()

    # ---------------- 线程主循环 ----------------

    def run(self):
        # QTimer 必须在自己的线程里创建，才会在 self.exec_() 的事件循环里触发
        self.is_running = True
        self._starting = False
        self._timer = QTimer()
        self._timer.setInterval(TICK_INTERVAL_MS)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        logger.debug("批量处理调度器启动（并发上限 %d）", self.max_concurrent_tasks)
        try:
            self.exec_()
        finally:
            if self._timer is not None:
                self._timer.stop()
                self._timer = None
            self.is_running = False
            self._quitting = False
            logger.debug("批量处理调度器退出")

    # ---------------- 调度 ----------------

    def _running_count(self) -> int:
        with self._lock:
            tasks = list(self.current_tasks.values())
        return sum(1 for t in tasks if t.is_running())

    # ---------------- r22：处理状态（任务栏托盘「开始/暂停」按钮用） ----------------

    def has_active_work(self) -> bool:
        """是否有任务真的在跑：有 RUNNING 任务，或处在「开始处理」后尚未全部停下的阶段（含等待派发/重试等待）。

        已暂停（is_paused）或全部完成/失败/取消/清空 → False，此时托盘菜单显示「开始」。
        """
        if self._paused or self._pausing:
            return False
        with self._lock:
            tasks = list(self.current_tasks.values())
            pending = bool(self._pending) or bool(self._retry_queue)
        if any(t.status == BatchTaskStatus.RUNNING for t in tasks):
            return True
        return pending and bool(self.is_running or self.isRunning())

    def _emit_processing_active(self) -> None:
        active = self.has_active_work()
        if active != self._active_reported:
            self._active_reported = active
            self.processing_active.emit(active)

    def _tick(self) -> None:
        try:
            self._prune_threads()
            self._check_cancel_timeouts()
            self._finish_pausing_tasks()
            self._emit_processing_active()
            if self._paused or self._pausing:
                # r18：暂停中/已暂停：不派发新任务、不派发重试（运行中的任务由 _finish_pausing_tasks 收尾）
                return
            self._dispatch_retries()
            self._dispatch_pending()
        except Exception:  # noqa: BLE001 - 调度器不能因为单个任务崩掉
            logger.exception("批量处理调度失败")

    # ---------------- r13：报错自动重试 ----------------

    def _dispatch_retries(self) -> None:
        """到期且仍有效的重试任务重新启动（占用原来的并发名额，状态仍是 RUNNING）。"""
        now = time.monotonic()
        due = []
        with self._lock:
            keep = []
            for ready_at, task in self._retry_queue:
                if ready_at <= now:
                    due.append(task)
                else:
                    keep.append((ready_at, task))
            self._retry_queue = keep
        for task in due:
            if task.status != BatchTaskStatus.RUNNING or not task.retry_pending:
                continue
            task.retry_pending = False
            if task.cancel_event.is_set():
                self._finalize(task, BatchTaskStatus.CANCELLED)
                continue
            logger.info(
                "开始自动重试（第 %d/%d 次）：%s（%s）",
                task.retries_used,
                task.max_retries,
                task.file_path,
                task.task_type,
            )
            self.task_progress.emit(
                task.file_path,
                task.progress,
                f"正在重试（{task.retries_used}/{task.max_retries}）：{task.error_message}",
            )
            self._run_task_attempt(task)

    def _schedule_retry_or_fail(self, batch_task: BatchTask, error: str, kind: str = "") -> None:
        """决定是安排一次重试还是最终失败。kind = 失败时正在执行的阶段（transcribe/subtitle/synthesis）。"""
        if batch_task.status != BatchTaskStatus.RUNNING:
            return
        if batch_task.cancel_event.is_set():
            # 用户取消/应用退出触发的异常不算故障，不重试
            self._finalize(batch_task, BatchTaskStatus.CANCELLED)
            return
        batch_task.error_message = error
        if self._paused or self._pausing or batch_task.pause_requested:
            # r18：暂停期间任务出错（例如被暂停时线程抛出的异常）不算失败、不进入重试
            self._settle_paused_after_error(batch_task)
            return
        if batch_task.retries_used < batch_task.max_retries:
            batch_task.retries_used += 1
            batch_task.retry_pending = True
            # 让重试从失败的阶段继续：
            if (
                kind == "subtitle"
                and batch_task.task_type in (BatchTaskType.TRANS_SUB, BatchTaskType.FULL_PROCESS)
                and batch_task.transcribe_output
            ):
                batch_task.resume_stage = job_journal.STAGE_SUBTITLE
                batch_task.resume_payload = {"transcribe_output": batch_task.transcribe_output}
            elif (
                kind == "synthesis"
                and batch_task.task_type == BatchTaskType.FULL_PROCESS
                and batch_task.subtitle_output
            ):
                batch_task.resume_stage = job_journal.STAGE_SYNTHESIS
                batch_task.resume_payload = {
                    "video_path": batch_task.file_path,
                    "subtitle_path": batch_task.subtitle_output,
                }
            else:
                batch_task.resume_stage = ""
                batch_task.resume_payload = {}
            msg = task_retry.retry_message(batch_task.retries_used, error, batch_task.max_retries)
            batch_task.last_retry_message = msg
            logger.warning(
                "任务出错，将在 %s 秒后自动重试（第 %d/%d 次）：%s（%s）；错误：%s",
                self._retry_delay,
                batch_task.retries_used,
                batch_task.max_retries,
                batch_task.file_path,
                batch_task.task_type,
                error,
            )
            with self._lock:
                self._retry_queue.append((time.monotonic() + self._retry_delay, batch_task))
            self.task_progress.emit(batch_task.file_path, batch_task.progress, msg)
            return
        # 重试预算用尽 → 最终失败（错误信息保留最后一次）
        if batch_task.retries_used > 0:
            logger.error(
                "任务在 %d 次自动重试后仍然失败：%s（%s）；最后一次错误：%s",
                batch_task.retries_used,
                batch_task.file_path,
                batch_task.task_type,
                error,
            )
        batch_task.retry_pending = False
        self._finalize(batch_task, BatchTaskStatus.FAILED)

    def _prune_threads(self) -> None:
        """丢掉已经结束的工作线程引用（线程在收尾时仍需保留引用，否则 Qt 会报 Destroyed while running）。"""
        if self.threads:
            self.threads = [t for t in self.threads if t.isRunning()]

    def _dispatch_pending(self) -> None:
        while True:
            with self._lock:
                if self._paused or self._pausing:
                    return
                if not self._pending:
                    return
                if self._running_count() >= self.max_concurrent_tasks:
                    return
                task = self._pending.pop(0)
            if task.status != BatchTaskStatus.WAITING:
                continue
            self._start_task(task)

    def _check_cancel_timeouts(self) -> None:
        """取消任务的两种收尾：
        * 工作线程响应了协作取消（或本就卡在开始前）→ 线程已停止 → 记为已取消，立刻让出并发名额；
        * 超过宽限期仍未停止 → 兜底只 terminate 那一个线程，再记为已取消。
        """
        now = time.monotonic()
        with self._lock:
            tasks = list(self.current_tasks.values())
        for task in tasks:
            if not task.is_running() or not task.cancel_event.is_set():
                continue
            if getattr(task, "pause_requested", False):
                # r18：暂停任务由 _finish_pausing_tasks 按 PAUSED 结算，不走取消超时
                continue
            thread = task.current_thread
            if thread is None or not thread.isRunning():
                self._finalize(task, BatchTaskStatus.CANCELLED)
                continue
            if task.cancel_requested_at is None:
                task.cancel_requested_at = now
                continue
            if now - task.cancel_requested_at < self._cancel_grace:
                continue
            logger.warning(
                "任务取消超时（%.0fs），强制终止线程：%s", self._cancel_grace, task.file_path
            )
            try:
                thread.terminate()
                thread.wait(3000)
            except Exception:
                logger.exception("强制终止线程失败：%s", task.file_path)
            self._finalize(task, BatchTaskStatus.CANCELLED)

    # ---------------- 任务执行 ----------------

    def _start_task(self, batch_task: BatchTask) -> None:
        with self._lock:
            if self._paused or self._pausing:
                # r18：派发同时被暂停 —— 把任务放回队首，等恢复后再派发（不启动线程）
                if batch_task not in self._pending:
                    self._pending.insert(0, batch_task)
                return
            batch_task.status = BatchTaskStatus.RUNNING
            batch_task.pause_requested = False
            batch_task._pause_thread_stopped_at = None  # type: ignore[attr-defined]
        batch_task.progress = 0
        batch_task.cancel_requested_at = None
        self.task_progress.emit(batch_task.file_path, 0, str(BatchTaskStatus.RUNNING))
        self._run_task_attempt(batch_task)

    def _run_task_attempt(self, batch_task: BatchTask) -> None:
        """执行一次尝试：可能是首次运行，也可能是报错后的第 N 次重试（从失败的阶段继续）。"""
        logger.info("开始任务：%s（%s）", batch_task.file_path, batch_task.task_type)
        try:
            # ---- r7 崩溃续跑：若上次已做到字幕/合成阶段且中间产物仍在，从该阶段继续 ----
            resume_stage = getattr(batch_task, "resume_stage", "") or ""
            resume_payload = getattr(batch_task, "resume_payload", None) or {}
            if resume_stage and self._try_resume_from_stage(batch_task, resume_stage, resume_payload):
                return

            if batch_task.task_type == BatchTaskType.TRANSCRIBE:
                self._handle_transcribe_task(batch_task)
            elif batch_task.task_type == BatchTaskType.SUBTITLE:
                self._handle_subtitle_task(batch_task)
            elif batch_task.task_type == BatchTaskType.TRANS_SUB:
                self._handle_trans_sub_task(batch_task)
            elif batch_task.task_type == BatchTaskType.FULL_PROCESS:
                self._handle_full_process_task(batch_task)
            else:
                raise ValueError(f"未知任务类型: {batch_task.task_type}")
        except TaskCancelledError:
            self._finalize(batch_task, BatchTaskStatus.CANCELLED)
        except Exception as e:  # noqa: BLE001 - 单个任务失败不影响其它任务
            logger.exception("处理任务失败: %s", e)
            self._schedule_retry_or_fail(batch_task, str(e))

    def _try_resume_from_stage(self, batch_task: BatchTask, stage: str, payload: dict) -> bool:
        """从上次中断的阶段继续。成功接管返回 True；数据缺失/文件已不存在返回 False（调用方从头跑）。"""
        batch_task.resume_stage = ""
        batch_task.resume_payload = {}
        try:
            if stage == job_journal.STAGE_SYNTHESIS and batch_task.task_type == BatchTaskType.FULL_PROCESS:
                video_path = payload.get("video_path")
                subtitle_path = payload.get("subtitle_path")
                if video_path and subtitle_path and os.path.exists(video_path) and os.path.exists(subtitle_path):
                    logger.info("续跑（合成阶段）：%s", batch_task.file_path)
                    synthesis_task = self.factory.create_synthesis_task(video_path, subtitle_path)
                    self._launch(batch_task, VideoSynthesisThread(synthesis_task), "synthesis", stage="last")
                    return True
            elif stage == job_journal.STAGE_SUBTITLE and batch_task.task_type in (
                BatchTaskType.TRANS_SUB,
                BatchTaskType.FULL_PROCESS,
            ):
                transcribe_output = payload.get("transcribe_output")
                if transcribe_output and os.path.exists(transcribe_output):
                    logger.info("续跑（字幕阶段）：%s", batch_task.file_path)
                    if batch_task.task_type == BatchTaskType.TRANS_SUB:
                        subtitle_task = self.factory.create_subtitle_task(
                            transcribe_output, need_next_task=True
                        )
                    else:
                        subtitle_task = self.factory.create_subtitle_task(
                            transcribe_output, batch_task.file_path, need_next_task=True
                        )
                    self._launch(batch_task, SubtitleThread(subtitle_task), "subtitle", stage="second")
                    return True
        except Exception as e:  # noqa: BLE001 - 续跑失败退回从头跑
            logger.warning("续跑失败，将从头上开始：%s（%s）", batch_task.file_path, e)
        # 中间产物不存在：把日志阶段退回起点
        self._journal_begin(batch_task)
        return False

    def _bridge_for(self, batch_task: BatchTask) -> _TaskBridge:
        bridge = self._bridges.get(batch_task.file_path)
        if bridge is None:
            bridge = _TaskBridge(self, batch_task)
            self._bridges[batch_task.file_path] = bridge
        return bridge

    def _launch(self, batch_task: BatchTask, thread: QThread, kind: str, stage: str = "") -> None:
        bridge = self._bridge_for(batch_task)
        batch_task.current_thread = thread
        thread._batch_stage = stage  # type: ignore[attr-defined]  # 进度映射用：first/second/last
        thread._batch_kind = kind  # type: ignore[attr-defined]  # r13：报错重试时判断失败在哪个阶段
        # 把本任务的取消事件交给工作线程（线程本地 cancel_event，检查点会读它）
        set_cancel_event_for_worker = getattr(thread, "set_cancel_event", None)
        if callable(set_cancel_event_for_worker):
            set_cancel_event_for_worker(batch_task.cancel_event)
        self.threads.append(thread)
        thread.progress.connect(bridge.on_progress)  # type: ignore[attr-defined]
        thread.error.connect(bridge.on_error)  # type: ignore[attr-defined]
        finished_signal = thread.finished  # type: ignore[attr-defined]
        if kind == "transcribe":
            finished_signal.connect(bridge.on_transcribe_finished)
        elif kind == "subtitle":
            finished_signal.connect(bridge.on_subtitle_finished)
        else:
            finished_signal.connect(bridge.on_synthesis_finished)
        thread.start()

    # --- 各任务类型的启动 ---

    def _handle_transcribe_task(self, batch_task: BatchTask):
        task = self.factory.create_transcribe_task(batch_task.file_path)
        self._launch(batch_task, TranscriptThread(task), "transcribe")

    def _handle_subtitle_task(self, batch_task: BatchTask):
        logger.info("开始处理字幕任务: %s", batch_task.file_path)
        task = self.factory.create_subtitle_task(batch_task.file_path)
        self._launch(batch_task, SubtitleThread(task), "subtitle")

    def _handle_trans_sub_task(self, batch_task: BatchTask):
        trans_task = self.factory.create_transcribe_task(
            batch_task.file_path, need_next_task=True
        )
        self._launch(batch_task, TranscriptThread(trans_task), "transcribe", stage="first")

    def _handle_full_process_task(self, batch_task: BatchTask):
        trans_task = self.factory.create_transcribe_task(
            batch_task.file_path, need_next_task=True
        )
        self._launch(batch_task, TranscriptThread(trans_task), "transcribe", stage="first")

    # --- 工作线程回调（都在调度器线程执行） ---

    def _on_worker_progress(self, batch_task: BatchTask, progress: int, message: str) -> None:
        # 各工作线程报的是“阶段内进度” 0..100；按任务类型/当前阶段映射到总进度区间：
        #   TRANSCRIBE / SUBTITLE：整段 0..100
        #   TRANS_SUB：转录 0..50，字幕 50..100
        #   FULL_PROCESS：转录 0..33，字幕 33..66，合成 66..100
        if batch_task.status != BatchTaskStatus.RUNNING:
            return
        p = min(100, max(0, int(progress)))
        thread = batch_task.current_thread
        stage = getattr(thread, "_batch_stage", "")
        if batch_task.task_type == BatchTaskType.TRANS_SUB:
            mapped = p // 2 if stage == "first" else 50 + p // 2
        elif batch_task.task_type == BatchTaskType.FULL_PROCESS:
            if stage == "first":
                mapped = p // 3
            elif stage == "second":
                mapped = 33 + p // 3
            else:
                mapped = 66 + (p * 34) // 100
        else:
            mapped = p
        batch_task.progress = max(batch_task.progress, mapped)
        self.task_progress.emit(batch_task.file_path, batch_task.progress, message)

    def _on_worker_error(self, batch_task: BatchTask, error: str) -> None:
        if batch_task.status != BatchTaskStatus.RUNNING:
            return
        if batch_task.cancel_event.is_set():
            # 取消引发的异常不当作错误：等线程真正退出后由 _check_cancel_timeouts 记为已取消
            return
        thread = batch_task.current_thread
        kind = getattr(thread, "_batch_kind", "") if thread is not None else ""
        self._detach_thread(batch_task)
        # r13：普通报错自动重试（最多 task_retry.MAX_TASK_RETRIES 次）；用尽才标 FAILED
        self._schedule_retry_or_fail(batch_task, error, kind)

    def _on_transcribe_finished(self, batch_task: BatchTask, task: TranscribeTask) -> None:
        if batch_task.status != BatchTaskStatus.RUNNING:
            return
        self._detach_thread(batch_task)
        if batch_task.cancel_event.is_set():
            if getattr(batch_task, "pause_requested", False):
                self._pause_after_stage_finished(batch_task, "transcribe", task)
                return
            self._finalize(batch_task, BatchTaskStatus.CANCELLED)
            return
        if batch_task.task_type == BatchTaskType.TRANSCRIBE:
            self._finalize(batch_task, BatchTaskStatus.COMPLETED)
            return
        # TRANS_SUB / FULL_PROCESS：转录完成后接着做字幕
        try:
            if not task or not task.output_path:
                raise ValueError("Task output_path is None")
            batch_task.transcribe_output = str(task.output_path)
            batch_task.last_output_path = str(task.output_path)
            batch_task.progress = max(batch_task.progress, 33)
            if batch_task.task_type == BatchTaskType.TRANS_SUB:
                subtitle_task = self.factory.create_subtitle_task(
                    task.output_path, need_next_task=True
                )
            else:
                subtitle_task = self.factory.create_subtitle_task(
                    task.output_path,
                    batch_task.file_path,
                    need_next_task=True,
                )
            # 转录产物已落盘：日志推进到字幕阶段，崩溃后可直接从字幕继续
            self._journal_update(
                batch_task,
                job_journal.STAGE_SUBTITLE,
                transcribe_output=str(task.output_path),
            )
            # 字幕阶段：TRANS_SUB 是第二段（50-100），FULL_PROCESS 是中段（33-66）
            self._launch(batch_task, SubtitleThread(subtitle_task), "subtitle", stage="second")
        except TaskCancelledError:
            self._finalize(batch_task, BatchTaskStatus.CANCELLED)
        except Exception as e:  # noqa: BLE001
            logger.exception("创建字幕任务失败: %s", e)
            self._schedule_retry_or_fail(batch_task, str(e), "subtitle")

    def _on_subtitle_finished(
        self, batch_task: BatchTask, video_path: str, subtitle_path: str
    ) -> None:
        if batch_task.status != BatchTaskStatus.RUNNING:
            return
        self._detach_thread(batch_task)
        if batch_task.cancel_event.is_set():
            if getattr(batch_task, "pause_requested", False):
                self._pause_after_stage_finished(batch_task, "subtitle", (video_path, subtitle_path))
                return
            self._finalize(batch_task, BatchTaskStatus.CANCELLED)
            return
        if batch_task.task_type == BatchTaskType.SUBTITLE:
            self._finalize(batch_task, BatchTaskStatus.COMPLETED)
            return
        if batch_task.task_type == BatchTaskType.TRANS_SUB:
            self._finalize(batch_task, BatchTaskStatus.COMPLETED)
            return
        # FULL_PROCESS：字幕完成后合成视频
        try:
            batch_task.progress = max(batch_task.progress, 66)
            batch_task.subtitle_output = str(subtitle_path or "")
            batch_task.last_output_path = str(subtitle_path or "") or batch_task.last_output_path
            # 字幕产物已落盘：日志推进到合成阶段，崩溃后可直接从合成继续
            self._journal_update(
                batch_task,
                job_journal.STAGE_SYNTHESIS,
                video_path=video_path,
                subtitle_path=subtitle_path,
            )
            synthesis_task = self.factory.create_synthesis_task(video_path, subtitle_path)
            self._launch(batch_task, VideoSynthesisThread(synthesis_task), "synthesis", stage="last")
        except Exception as e:  # noqa: BLE001
            logger.exception("创建视频合成任务失败: %s", e)
            self._schedule_retry_or_fail(batch_task, str(e), "synthesis")

    def _on_synthesis_finished(self, batch_task: BatchTask, task) -> None:
        if batch_task.status != BatchTaskStatus.RUNNING:
            return
        self._detach_thread(batch_task)
        if batch_task.cancel_event.is_set():
            if getattr(batch_task, "pause_requested", False):
                self._pause_after_stage_finished(batch_task, "synthesis", task)
                return
            self._finalize(batch_task, BatchTaskStatus.CANCELLED)
            return
        try:
            out = getattr(task, "output_path", "") or ""
            if out:
                batch_task.last_output_path = str(out)
        except Exception:  # noqa: BLE001
            pass
        self._finalize(batch_task, BatchTaskStatus.COMPLETED)

    def _detach_thread(self, batch_task: BatchTask) -> None:
        # 只解除“当前阶段线程”的绑定；线程对象本身仍留在 self.threads 里，
        # 等它真正结束（isRunning()==False）后由 _prune_threads() 回收引用。
        batch_task.current_thread = None

    def _finalize(self, batch_task: BatchTask, status: BatchTaskStatus) -> None:
        # r18：暂停走的是同一条协作退出通道（cancel_event），但语义是「暂停」而不是「取消」：
        # 任何以 CANCELLED 收尾的暂停任务在这里改记为 PAUSED（保留进度、不发 task_cancelled）。
        if status == BatchTaskStatus.CANCELLED and getattr(batch_task, "pause_requested", False):
            status = BatchTaskStatus.PAUSED
        # 暂停结算时用户已经点了恢复 → 直接放回队列（不再通知界面显示已暂停）
        auto_requeue = status == BatchTaskStatus.PAUSED and not self._paused and not self._pausing
        batch_task.status = status
        batch_task.retry_pending = False
        if status == BatchTaskStatus.PAUSED:
            # 暂停任务先移出「正在暂停」名单，再判断 auto_requeue 的最终形态
            try:
                if batch_task in self._pausing_tasks:
                    self._pausing_tasks.remove(batch_task)
            except Exception:  # noqa: BLE001
                pass
            auto_requeue = not self._paused and not self._pausing
        if status == BatchTaskStatus.COMPLETED:
            batch_task.progress = 100
            self._notify_completed(batch_task)
            self._record_processed(batch_task)
        elif status == BatchTaskStatus.FAILED:
            # 最终失败：error_message 保持最后一次的原始错误（r6 契约：task_error 第二参就是错误文本）
            self._notify_error(batch_task)
        elif status == BatchTaskStatus.CANCELLED:
            batch_task.progress = 0
            self._notify_cancelled(batch_task)
        elif status == BatchTaskStatus.PAUSED and not auto_requeue:
            # r18：暂停不是失败/取消：保留当前进度，只通知界面改状态（不写失败日志、不记处理记录）
            self._notify_paused(batch_task)
        self._detach_thread(batch_task)
        if status == BatchTaskStatus.PAUSED:
            # 暂停的任务在日志里记成 cancelled（不算 running，重启不会被当成崩溃续跑反复拉起）；
            # 用户恢复时 _requeue_paused_task → _journal_begin 会重新标 running。
            try:
                if self._journal_enabled:
                    job_journal.finish_job(self._journal_id(batch_task), "cancelled")
            except Exception:  # noqa: BLE001
                logger.exception("结束暂停任务日志失败")
        else:
            self._journal_finish(batch_task, status)
        if status == BatchTaskStatus.PAUSED:
            if auto_requeue:
                self._requeue_paused_task(batch_task)
            self._maybe_finish_pausing()

    def _requeue_paused_task(self, batch_task: BatchTask) -> None:
        """把已暂停的任务重新放回等待队列（不派发；由调度器 _tick 按并发派发）。"""
        with self._lock:
            batch_task.status = BatchTaskStatus.WAITING
            batch_task.progress = 0
            batch_task.cancel_event = threading.Event()
            batch_task.cancel_requested_at = None
            batch_task.pause_requested = False
            batch_task.retry_pending = False
            batch_task.retries_used = 0  # 恢复后从头跑，重试预算重新计
            batch_task.error_message = ""
            batch_task._pause_thread_stopped_at = None  # type: ignore[attr-defined]
            self._bridges.pop(batch_task.file_path, None)
            if batch_task not in self._pending:
                self._pending.append(batch_task)
        self._journal_begin(batch_task)
        self.task_progress.emit(batch_task.file_path, 0, str(BatchTaskStatus.WAITING))

    def _notify_completed(self, batch_task: BatchTask) -> None:
        self.task_completed.emit(batch_task.file_path)

    def _record_processed(self, batch_task: BatchTask) -> None:
        """r15：任务成功完成 → 写入「已处理视频记录表」（失败只记日志，不影响任务结果）。"""
        if not self._ledger_enabled:
            return
        try:
            from videocaptioner.core.utils import processed_ledger

            if not os.path.isfile(batch_task.file_path):
                return
            processed_ledger.mark_processed(
                batch_task.file_path,
                output_path=getattr(batch_task, "last_output_path", "") or "",
                source=self._ledger_source,
            )
        except Exception:  # noqa: BLE001
            logger.exception("写入已处理视频记录表失败：%s", batch_task.file_path)

    def _notify_error(self, batch_task: BatchTask) -> None:
        self.task_error.emit(batch_task.file_path, batch_task.error_message)

    def _notify_cancelled(self, batch_task: BatchTask) -> None:
        self.task_cancelled.emit(batch_task.file_path)

    def _notify_paused(self, batch_task: BatchTask) -> None:
        self.task_paused.emit(batch_task.file_path)

    # ---------------- r18：暂停 / 恢复 ----------------

    @property
    def is_paused(self) -> bool:
        """调度器当前是否处于暂停状态（已暂停或正在暂停过程中）。"""
        return bool(self._paused or self._pausing)

    def pause_all(self) -> int:
        """暂停当前队列里的所有任务，返回受影响的任务数（运行中 + 等待中）。

        * 运行中的任务：发协作信号让工作线程在最近的检查点退出（不记为失败/取消，不写处理记录）；
          线程退出后状态变为「已暂停」（PAUSED），保留进度；
        * 等待中的任务：原地保持「等待中」，不再被派发（恢复后继续按原并发上限派发）；
        * 之后 add_task 进来的新任务也只排队不派发，直到 resume_all()。
        """
        with self._lock:
            self._paused = True
            tasks = list(self.current_tasks.values())
            now = time.monotonic()
            affected = 0
            for task in tasks:
                if task.status == BatchTaskStatus.WAITING:
                    affected += 1  # 等待中的原地冻结（不派发）
                elif task.status == BatchTaskStatus.RUNNING:
                    affected += 1
                    task.pause_requested = True
                    task.retry_pending = False
                    task._pause_thread_stopped_at = None  # type: ignore[attr-defined]
                    if task not in self._pausing_tasks:
                        self._pausing_tasks.append(task)
                    task.cancel_event.set()
                    task.cancel_requested_at = now
                    thread = task.current_thread
                    if thread is None or not thread.isRunning():
                        # 还没真正启动线程（或线程刚退出）：直接记为已暂停
                        pass
            self._retry_queue = [x for x in self._retry_queue if x[1].status == BatchTaskStatus.RUNNING]
            pending = list(tasks)
        # 清理重试标记：暂停期间不再派发重试；恢复后按需继续
        for task in pending:
            if task.status == BatchTaskStatus.RUNNING and task.pause_requested:
                task.retry_pending = False
        if affected:
            self._pausing = any(t.status == BatchTaskStatus.RUNNING for t in pending)
        else:
            self._pausing = False
        # 具体结算（PAUSED）统一由调度器线程在 _tick → _finish_pausing_tasks 里完成（约 100~300ms 内）
        logger.info("批量处理已暂停：%d 个任务受影响（运行中 %d）", affected, sum(1 for t in pending if t.pause_requested))
        self.pause_changed.emit(True)
        return affected

    def _finish_pausing_tasks(self) -> None:
        """把已经停止工作线程的暂停任务结算为 PAUSED。

        工作线程收到 cancel_event 后自行退出；但「真正做完」的任务也会先结束线程、再由排队的 finished
        信号通知调度器。因此线程刚停下的头 0.15s 先让 finished 事件派发（完成的任务按完成结算），
        超过这个宽限仍未结算的才作为「暂停」收尾；超过取消宽限期线程仍不退出的兜底 terminate。
        """
        with self._lock:
            candidates = list(self._pausing_tasks)
        now = time.monotonic()
        for task in candidates:
            if task.status != BatchTaskStatus.RUNNING:
                continue
            if not task.pause_requested:
                # 暂停过程中用户又显式取消了这个任务：交给取消流程处理，不再当暂停结算
                continue
            thread = task.current_thread
            if thread is None:
                self._finalize(task, BatchTaskStatus.PAUSED)
                continue
            if not thread.isRunning():
                stopped_at = getattr(task, "_pause_thread_stopped_at", None)
                if stopped_at is None:
                    task._pause_thread_stopped_at = now  # type: ignore[attr-defined]
                    continue
                if now - stopped_at >= 0.15:
                    self._finalize(task, BatchTaskStatus.PAUSED)
                continue
            if task.cancel_requested_at is None:
                task.cancel_requested_at = now
                continue
            grace = self._cancel_grace
            if now - task.cancel_requested_at < grace:
                continue
            logger.warning("暂停等待超时（%.0fs），强制终止线程：%s", grace, task.file_path)
            try:
                thread.terminate()
                thread.wait(3000)
            except Exception:
                logger.exception("强制终止线程失败：%s", task.file_path)
            self._finalize(task, BatchTaskStatus.PAUSED)
        self._maybe_finish_pausing()

    def _pause_after_stage_finished(self, batch_task: BatchTask, kind: str, payload) -> None:
        """r18：暂停请求发出时某个阶段的工作线程已经正常做完 —— 已完成的成果不浪费：
        * 这是整条任务的最后一个阶段 → 直接按「已完成」结算（写入处理记录）；
        * 还有后续阶段 → 记下阶段产物并设置 resume_stage，状态记为 PAUSED；恢复后从下一阶段继续。
        """
        try:
            if kind == "transcribe":
                task = payload
                out = str(getattr(task, "output_path", "") or "") if task is not None else ""
                if batch_task.task_type == BatchTaskType.TRANSCRIBE:
                    self._finalize(batch_task, BatchTaskStatus.COMPLETED)
                    return
                if out and os.path.exists(out):
                    batch_task.transcribe_output = out
                    batch_task.last_output_path = out
                    batch_task.progress = max(batch_task.progress, 50 if batch_task.task_type == BatchTaskType.TRANS_SUB else 33)
                    batch_task.resume_stage = job_journal.STAGE_SUBTITLE
                    batch_task.resume_payload = {"transcribe_output": out}
                self._finalize(batch_task, BatchTaskStatus.PAUSED)
                return
            if kind == "subtitle":
                video_path, subtitle_path = payload
                if batch_task.task_type in (BatchTaskType.SUBTITLE, BatchTaskType.TRANS_SUB):
                    if subtitle_path:
                        batch_task.last_output_path = str(subtitle_path)
                    self._finalize(batch_task, BatchTaskStatus.COMPLETED)
                    return
                # FULL_PROCESS：字幕做完了，下一步合成
                if subtitle_path:
                    batch_task.subtitle_output = str(subtitle_path)
                    batch_task.last_output_path = str(subtitle_path)
                    batch_task.progress = max(batch_task.progress, 66)
                if video_path and subtitle_path and os.path.exists(video_path) and os.path.exists(subtitle_path):
                    batch_task.resume_stage = job_journal.STAGE_SYNTHESIS
                    batch_task.resume_payload = {"video_path": str(video_path), "subtitle_path": str(subtitle_path)}
                self._finalize(batch_task, BatchTaskStatus.PAUSED)
                return
            # synthesis：最后阶段完成 → 任务完成
            out = getattr(payload, "output_path", "") or ""
            if out:
                batch_task.last_output_path = str(out)
            self._finalize(batch_task, BatchTaskStatus.COMPLETED)
        except Exception:  # noqa: BLE001
            logger.exception("暂停收尾处理失败：%s", batch_task.file_path)
            self._finalize(batch_task, BatchTaskStatus.PAUSED)

    def _maybe_finish_pausing(self) -> None:
        with self._lock:
            still = [t for t in self._pausing_tasks if t.status == BatchTaskStatus.RUNNING]
            self._pausing_tasks = still
            if not still:
                self._pausing = False

    def _settle_paused_after_error(self, batch_task: BatchTask) -> None:
        """暂停期间任务报错：等线程退出后结算为 PAUSED（不算失败，不重试）。"""
        if batch_task.status == BatchTaskStatus.RUNNING:
            thread = batch_task.current_thread
            if thread is None or not thread.isRunning():
                self._finalize(batch_task, BatchTaskStatus.PAUSED)

    def resume_all(self) -> int:
        """恢复被 pause_all 暂停的任务：PAUSED → WAITING 重新入队，并按原并发继续派发。
        返回重新放回队列的任务数。"""
        requeued = 0
        to_requeue = []
        with self._lock:
            self._paused = False
            self._pausing = False
            # 注意：不强行清空 _pausing_tasks —— 仍在退出途中的线程由 _finish_pausing_tasks 结算，
            # 结算时因 _paused/_pausing 已为 False 会立即自动重新入队（_finalize → auto_requeue）。
            for task in list(self.current_tasks.values()):
                if task.status == BatchTaskStatus.PAUSED:
                    to_requeue.append(task)
                    requeued += 1
        for task in to_requeue:
            self._requeue_paused_task(task)
        logger.info("批量处理已恢复：%d 个已暂停任务重新排队", requeued)
        with self._lock:
            pending_exists = bool(self._pending)
            running = any(t.status == BatchTaskStatus.RUNNING for t in self.current_tasks.values())
        if pending_exists or running:
            self._ensure_started()
        self.pause_changed.emit(False)
        self._active_reported = False
        self._emit_processing_active()
        return requeued

    # ---------------- 对外操作 ----------------

    def stop_task(self, file_path: str):
        """取消单个任务：排队中的直接移除，运行中的发协作取消信号。"""
        with self._lock:
            task = self.current_tasks.get(file_path)
            if task is None:
                return
            if task in self._pending:
                self._pending.remove(task)
                pending_only = True
            else:
                pending_only = False
        task.pause_requested = False  # r18：显式取消优先于暂停
        if pending_only and task.status == BatchTaskStatus.WAITING:
            task.status = BatchTaskStatus.CANCELLED
            self._finalize(task, BatchTaskStatus.CANCELLED)
            return
        task.cancel_event.set()
        task.cancel_requested_at = time.monotonic()
        thread = task.current_thread
        if task.status == BatchTaskStatus.WAITING or thread is None or not thread.isRunning():
            self._finalize(task, BatchTaskStatus.CANCELLED)

    def stop_all(self):
        """取消所有任务并等待工作线程退出（应用关闭 / 清空列表时用）。"""
        with self._lock:
            tasks = list(self.current_tasks.values())
            self._pending.clear()
            self._retry_queue.clear()
        now = time.monotonic()
        for task in tasks:
            task.retry_pending = False
            if task.status in (BatchTaskStatus.WAITING, BatchTaskStatus.RUNNING):
                task.cancel_event.set()
                task.cancel_requested_at = task.cancel_requested_at or now
        self._quitting = True
        self.is_running = False
        # r18：清空列表/退出时同时解除暂停状态
        self._paused = False
        self._pausing = False
        self._pausing_tasks = []
        for task in tasks:
            task.pause_requested = False
        if self.isRunning():
            # quit() 线程安全：调度器线程的 exec_() 会返回
            self.quit()
            if not self.wait(8000):
                logger.warning("批量处理调度器未在 8 秒内退出")
        # 等工作线程响应取消（协作取消通常 <1s），到总截止时间仍未退出的兜底 terminate
        deadline = time.monotonic() + 10.0
        for thread in list(self.threads):
            remaining_ms = int(max(0.1, deadline - time.monotonic()) * 1000)
            try:
                if thread.isRunning() and not thread.wait(min(remaining_ms, 3000)):
                    logger.warning("取消超时，强制终止工作线程：%s", type(thread).__name__)
                    thread.terminate()
                    thread.wait(2000)
            except Exception:
                logger.exception("等待工作线程退出失败")
        for task in tasks:
            if task.status in (BatchTaskStatus.WAITING, BatchTaskStatus.RUNNING):
                task.status = BatchTaskStatus.CANCELLED
                task.progress = 0
                self._journal_finish(task, BatchTaskStatus.CANCELLED)
        self.threads.clear()
        self._bridges.clear()
        with self._lock:
            self.current_tasks.clear()
        self._quitting = False
        self._active_reported = False
        self.processing_active.emit(False)
