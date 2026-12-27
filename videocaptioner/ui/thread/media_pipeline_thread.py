"""媒体流水线后台线程（QThread 包装 Core PipelineRunner）。

* 所有网络/解压/编码工作都在 Python 线程里跑（``threading.Thread``，daemon），
  Qt 侧只负责接收事件信号并刷新界面；不使用 QThread.terminate()。
* 解压码弹窗：后台线程调用 ``ask_password_callback(task_id, path, header_enc)`` →
  本类通过 ``request_password`` 信号抛到 GUI 线程弹 ``ArchivePasswordDialog``，
  用 ``threading.Event`` 阻塞工作线程直到用户确认/取消。

事件字典 (``event`` 信号)：
  task_update / task_log / task_stage / task_done / password_request
"""

from __future__ import annotations

import threading
import uuid
from typing import Dict, List, Optional

from PyQt5.QtCore import QObject, pyqtSignal

from videocaptioner.core.media_pipeline.link_parse import ParsedLink
from videocaptioner.core.media_pipeline.models import PipelineSettings
from videocaptioner.core.media_pipeline.task_runner import PipelineRunner, TaskState


class MediaPipelineThread(QObject):
    """信号：event(dict) 通用事件；passwordRequest(str task_id, str path, bool header_enc, object token)。"""

    event = pyqtSignal(dict)
    passwordRequest = pyqtSignal(str, str, bool, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._runner: Optional[PipelineRunner] = None
        self._pending_passwords: Dict[str, tuple] = {}
        self._lock = threading.Lock()

    # ---- 对外 ----
    def start_tasks(self, links: List[ParsedLink], settings: PipelineSettings) -> List[TaskState]:
        """为每条链接建任务并启动；返回新任务列表。"""
        runner = PipelineRunner(settings, emit=self._on_event, ask_password_callback=self._ask_password)
        self._runner = runner
        tasks = []
        for ln in links:
            tid = uuid.uuid4().hex[:8]
            tasks.append(runner.add(tid, ln, settings))
        runner.start()
        return tasks

    def stop(self) -> None:
        if self._runner is not None:
            self._runner.stop()
            self.release_all_passwords(None)

    def is_running(self) -> bool:
        return self._runner is not None and self._runner.running

    @property
    def runner(self) -> Optional[PipelineRunner]:
        return self._runner

    # ---- 口令弹窗往返 ----
    def _ask_password(self, task_id: str, path: str, header_enc: bool) -> Optional[str]:
        token = threading.Event()
        box = {"value": None, "event": token}
        with self._lock:
            self._pending_passwords[task_id] = box
        self.passwordRequest.emit(task_id, path, header_enc, box)
        token.wait()
        with self._lock:
            self._pending_passwords.pop(task_id, None)
        return box["value"]

    def release_password(self, task_id: str, value: Optional[str]) -> None:
        with self._lock:
            box = self._pending_passwords.get(task_id)
            if box is None:
                return
            box["value"] = value
            box["event"].set()

    def release_all_passwords(self, value: Optional[str] = None) -> None:
        with self._lock:
            for box in self._pending_passwords.values():
                box["value"] = value
                box["event"].set()

    # ---- 事件转发 ----
    def _on_event(self, ev: dict) -> None:
        self.event.emit(ev)
