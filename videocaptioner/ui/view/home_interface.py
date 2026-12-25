import os
import uuid
from typing import Optional

from PyQt5.QtWidgets import QSizePolicy, QStackedWidget, QVBoxLayout, QWidget
from qfluentwidgets import SegmentedWidget

from videocaptioner.core.llm.context import generate_task_id
from videocaptioner.core.utils import job_journal, task_retry
from videocaptioner.core.utils.logger import setup_logger
from videocaptioner.ui.task_factory import TaskFactory
from videocaptioner.ui.view.subtitle_interface import SubtitleInterface
from videocaptioner.ui.view.task_creation_interface import TaskCreationInterface
from videocaptioner.ui.view.transcription_interface import TranscriptionInterface
from videocaptioner.ui.view.video_synthesis_interface import VideoSynthesisInterface

logger = setup_logger("home_interface")


class HomeInterface(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._current_task_id: Optional[str] = None  # 当前流程的任务 ID
        # r7 崩溃续跑：记录当前单文件流水线的日志 id 与中间路径
        self._single_job_id: Optional[str] = None
        self._single_task_id: Optional[str] = None
        self._single_original_file: str = ""
        self._single_transcript_path: str = ""
        # r15：单文件流程最终合成成功时，把原始视频写入「已处理视频记录表」
        self._single_output_path: str = ""
        # r13：单文件流水线报错自动重试（最多 MAX_TASK_RETRIES 次；每个阶段重新计数）
        self._single_retries_used: int = 0
        self._single_retry_stage: str = ""
        self._single_retry_delay = float(task_retry.TASK_RETRY_DELAY_SECONDS)
        self._single_retry_timer = None

        # 设置对象名称和样式
        self.setObjectName("HomeInterface")
        self.setStyleSheet(
            """
            HomeInterface{background: white}
        """
        )

        # 创建分段控件和堆叠控件
        self.pivot = SegmentedWidget(self)
        self.pivot.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)

        self.stackedWidget = QStackedWidget(self)
        self.vBoxLayout = QVBoxLayout(self)

        # 添加子界面
        self.task_creation_interface = TaskCreationInterface(self)
        self.transcription_interface = TranscriptionInterface(self)
        self.subtitle_optimization_interface = SubtitleInterface(self)
        self.video_synthesis_interface = VideoSynthesisInterface(self)

        self.addSubInterface(
            self.task_creation_interface, "TaskCreationInterface", self.tr("任务创建")
        )
        self.addSubInterface(
            self.transcription_interface, "TranscriptionInterface", self.tr("语音转录")
        )
        self.addSubInterface(
            self.subtitle_optimization_interface,
            "SubtitleInterface",
            self.tr("字幕优化与翻译"),
        )
        self.addSubInterface(
            self.video_synthesis_interface,
            "VideoSynthesisInterface",
            self.tr("字幕视频合成"),
        )

        self.vBoxLayout.addWidget(self.pivot)
        self.vBoxLayout.addWidget(self.stackedWidget)
        self.vBoxLayout.setContentsMargins(30, 10, 30, 30)

        self.stackedWidget.currentChanged.connect(self.onCurrentIndexChanged)
        self.stackedWidget.setCurrentWidget(self.task_creation_interface)
        self.pivot.setCurrentItem("TaskCreationInterface")

        self.task_creation_interface.finished.connect(self.switch_to_transcription)
        self.transcription_interface.finished.connect(
            self.switch_to_subtitle_optimization
        )
        self.subtitle_optimization_interface.finished.connect(
            self.switch_to_video_synthesis
        )

    def _new_single_job_id(self) -> str:
        return f"single-{uuid.uuid4().hex[:12]}"

    def _complete_single_job(self, job_id: str) -> None:
        try:
            job_journal.finish_job(job_id, "done")
        except Exception:  # noqa: BLE001
            logger.exception("写入单任务完成日志失败")
        self._cancel_single_retry_timer()
        self._single_retries_used = 0
        # r15：只有「合成阶段成功完成」才把原始视频写入已处理记录表（仅转录/仅字幕的中间阶段不算）
        if getattr(self, "_single_job_id", None) == job_id:
            self._record_single_processed(job_id)
        if self._single_job_id == job_id:
            self._single_job_id = None
            self._single_original_file = ""
            self._single_transcript_path = ""
            self._single_output_path = ""

    def _record_single_processed(self, job_id: str) -> None:
        """r15：单文件流程在合成阶段成功后，把原始视频写入「已处理视频记录表」。失败只记日志。"""
        try:
            job = job_journal.get_job(job_id)
            stage = getattr(job, "stage", "") if job is not None else ""
            if stage != job_journal.STAGE_SYNTHESIS:
                return
            payload = dict(getattr(job, "payload", {}) or {})
            original = (
                payload.get("original_file")
                or getattr(self, "_single_original_file", "")
                or payload.get("file_path")
                or ""
            )
            if not original or not os.path.isfile(str(original)):
                return
            output = getattr(self, "_single_output_path", "") or payload.get("output_path", "")
            from videocaptioner.core.utils import processed_ledger

            processed_ledger.mark_processed(str(original), output_path=str(output or ""), source="single")
        except Exception:  # noqa: BLE001
            logger.exception("写入单文件处理记录失败：%s", job_id)

    def _fail_single_job(self, job_id: str, *_args) -> None:
        """任务报错（不是崩溃）→ 标记失败，避免下次启动反复重试必然失败的任务。"""
        self._cancel_single_retry_timer()
        self._single_retries_used = 0
        try:
            job_journal.finish_job(job_id, "failed")
        except Exception:  # noqa: BLE001
            logger.exception("写入单任务失败日志失败")
        if self._single_job_id == job_id:
            self._single_job_id = None

    # ---------------- r13：单任务报错自动重试 ----------------

    def _reset_single_retry(self) -> None:
        """进入一个新阶段（或全新任务）时清空重试预算。"""
        self._cancel_single_retry_timer()
        self._single_retries_used = 0

    def _single_retry_timer_obj(self):
        # 用 self.__dict__ 读写：测试会用 HomeInterface.__new__ 构造（未调 QWidget.__init__），
        # 对未注册的 Qt 子类属性做 getattr 会触发 "super-class __init__() was never called"。
        if self.__dict__.get("_single_retry_timer") is None:
            from PyQt5.QtCore import QTimer

            self.__dict__["_single_retry_timer"] = QTimer(self)
            self.__dict__["_single_retry_timer"].setSingleShot(True)
        return self.__dict__["_single_retry_timer"]

    def _cancel_single_retry_timer(self) -> None:
        timer = self.__dict__.get("_single_retry_timer")
        if timer is not None:
            try:
                timer.stop()
            except Exception:  # noqa: BLE001
                pass
        self.__dict__["_single_retry_stage"] = ""

    def _hook_single_thread(self, job_id: str, stage: str, thread) -> None:
        """把(重)启动后的工作线程 error 信号接到重试逻辑上。"""
        if thread is None:
            return
        try:
            thread.error.connect(lambda *_: self._on_single_stage_error(job_id, stage))
        except Exception:  # noqa: BLE001
            logger.debug("挂接单任务错误信号失败", exc_info=True)

    def _on_single_stage_error(self, job_id: str, stage: str) -> None:
        """单任务某阶段报错：未用尽重试预算 → 延迟后从该阶段重新启动；用尽 → 最终失败。"""
        if self._single_job_id != job_id:
            return  # 旧任务/已被替换，忽略迟到的错误信号
        used = getattr(self, "_single_retries_used", 0)
        if used >= task_retry.MAX_TASK_RETRIES:
            # 预算用尽：已经重试过 MAX 次仍失败 → 真正失败
            self._cancel_single_retry_timer()
            self._fail_single_job(job_id)
            try:
                from qfluentwidgets import InfoBar, InfoBarPosition

                InfoBar.error(
                    title=self.tr("任务失败"),
                    content=self.tr(f"已自动重试 {task_retry.MAX_TASK_RETRIES} 次仍然失败，任务已停止"),
                    duration=5000,
                    position=InfoBarPosition.TOP,
                    parent=self.window(),
                )
            except Exception:  # noqa: BLE001
                pass
            return
        self._single_retries_used = used + 1
        attempt = self._single_retries_used
        self._single_retry_stage = stage
        delay = float(getattr(self, "_single_retry_delay", task_retry.TASK_RETRY_DELAY_SECONDS))
        delay_ms = max(10, int(delay * 1000))
        msg = task_retry.retry_message(attempt, "", task_retry.MAX_TASK_RETRIES)
        logger.warning(
            "单任务阶段 %s 出错，%s 秒后自动重试（第 %d/%d 次）：%s",
            stage,
            delay,
            attempt,
            task_retry.MAX_TASK_RETRIES,
            job_id,
        )
        try:
            from qfluentwidgets import InfoBar, InfoBarPosition

            InfoBar.warning(
                title=self.tr("任务出错，正在自动重试"),
                content=self.tr(msg),
                duration=3000,
                position=InfoBarPosition.TOP,
                parent=self.window(),
            )
        except Exception:  # noqa: BLE001
            pass
        timer = self._single_retry_timer_obj()
        try:
            timer.timeout.disconnect()
        except Exception:  # noqa: BLE001
            pass
        timer.timeout.connect(lambda: self._retry_single_stage(job_id, stage, attempt))
        timer.start(delay_ms)

    def _retry_single_stage(self, job_id: str, stage: str, attempt: int) -> None:
        """QTimer 到点：用同一个 task 重新启动失败的那个阶段（成功则流程照常继续）。"""
        if self._single_job_id != job_id or attempt != getattr(self, "_single_retries_used", 0):
            return
        try:
            if stage == "transcribe":
                self.transcription_interface.process()
                thread = getattr(
                    self.transcription_interface.video_info_card, "transcript_thread", None
                )
            elif stage == "subtitle":
                iface = self.subtitle_optimization_interface
                if getattr(iface, "_is_processing", lambda: False)():
                    # 上一轮线程还在收尾：稍后再试，不消耗额外重试次数
                    from PyQt5.QtCore import QTimer

                    QTimer.singleShot(200, lambda: self._retry_single_stage(job_id, stage, attempt))
                    return
                iface.process()
                thread = getattr(iface, "subtitle_optimization_thread", None)
            elif stage == "synthesis":
                self.video_synthesis_interface.process()
                thread = getattr(
                    self.video_synthesis_interface, "video_synthesis_thread", None
                )
                if thread is not None:
                    # 重试用的是新线程：完成后同样把日志标 done，避免下次启动重复恢复
                    try:
                        thread.finished.connect(lambda *_: self._complete_single_job(job_id))
                    except Exception:  # noqa: BLE001
                        logger.debug("挂接合成完成信号失败", exc_info=True)
            else:
                return
            self._hook_single_thread(job_id, stage, thread)
            logger.info("单任务第 %d/%d 次重试已启动（阶段 %s）", attempt, task_retry.MAX_TASK_RETRIES, stage)
        except Exception:  # noqa: BLE001
            logger.exception("重试启动失败（阶段 %s）", stage)
            # 启动就抛异常也算一次失败 → 继续走预算判断（可能再排一次或最终失败）
            self._on_single_stage_error(job_id, stage)

    def switch_to_transcription(self, file_path, job_id: Optional[str] = None):
        # 流程开始，生成新的 task_id
        if not job_id:
            job_id = self._new_single_job_id()
        self._reset_single_retry()
        self._single_job_id = job_id
        self._single_original_file = file_path
        self._single_transcript_path = ""
        self._current_task_id = generate_task_id()
        self._single_task_id = self._current_task_id
        try:
            job_journal.begin_job(
                job_id,
                job_journal.KIND_SINGLE,
                job_journal.STAGE_TRANSCRIBE,
                {
                    "file_path": file_path,
                    "original_file": file_path,
                    "task_id": self._current_task_id,
                },
            )
        except Exception:  # noqa: BLE001
            logger.exception("写入转录阶段日志失败")

        transcribe_task = TaskFactory.create_transcribe_task(
            file_path, need_next_task=True, task_id=self._current_task_id
        )
        self.transcription_interface.set_task(transcribe_task)
        self.transcription_interface.process()
        try:
            thread = getattr(
                self.transcription_interface.video_info_card, "transcript_thread", None
            )
            if thread is not None:
                # r13：报错不再直接判失败 → 进入自动重试（最多 3 次）
                thread.error.connect(lambda *_: self._on_single_stage_error(job_id, "transcribe"))
        except Exception:  # noqa: BLE001
            logger.debug("挂接转录错误信号失败", exc_info=True)
        self.stackedWidget.setCurrentWidget(self.transcription_interface)
        self.pivot.setCurrentItem("TranscriptionInterface")

    def switch_to_subtitle_optimization(
        self, file_path, video_path, job_id: Optional[str] = None
    ):
        # 继续使用同一个 task_id
        if not job_id:
            job_id = self._single_job_id or self._new_single_job_id()
        self._reset_single_retry()
        self._single_job_id = job_id
        self._single_transcript_path = file_path
        if not self._single_original_file:
            self._single_original_file = video_path
        if not self._current_task_id:
            self._current_task_id = generate_task_id()
        self._single_task_id = self._current_task_id
        try:
            job_journal.update_job(
                job_id,
                stage=job_journal.STAGE_SUBTITLE,
                payload={
                    "file_path": file_path,
                    "video_path": video_path,
                    "original_file": self._single_original_file or video_path,
                    "task_id": self._current_task_id,
                },
            )
        except Exception:  # noqa: BLE001
            logger.exception("写入字幕阶段日志失败")
        subtitle_task = TaskFactory.create_subtitle_task(
            file_path, video_path, need_next_task=True, task_id=self._current_task_id
        )
        self.subtitle_optimization_interface.set_task(subtitle_task)
        self.subtitle_optimization_interface.process()
        try:
            thread = getattr(
                self.subtitle_optimization_interface,
                "subtitle_optimization_thread",
                None,
            )
            if thread is not None:
                # r13：报错进入自动重试（最多 3 次），从字幕阶段重新启动
                thread.error.connect(lambda *_: self._on_single_stage_error(job_id, "subtitle"))
        except Exception:  # noqa: BLE001
            logger.debug("挂接字幕错误信号失败", exc_info=True)
        self.stackedWidget.setCurrentWidget(self.subtitle_optimization_interface)
        self.pivot.setCurrentItem("SubtitleInterface")

    def switch_to_video_synthesis(
        self, video_path, subtitle_path, job_id: Optional[str] = None
    ):
        # 继续使用同一个 task_id，流程结束后清空
        if not job_id:
            job_id = self._single_job_id or self._new_single_job_id()
        self._reset_single_retry()
        self._single_job_id = job_id
        task_id = self._single_task_id or self._current_task_id or generate_task_id()
        try:
            job_journal.update_job(
                job_id,
                stage=job_journal.STAGE_SYNTHESIS,
                payload={
                    "file_path": self._single_transcript_path,
                    "original_file": self._single_original_file or video_path,
                    "video_path": video_path,
                    "subtitle_path": subtitle_path,
                    "task_id": task_id,
                },
            )
        except Exception:  # noqa: BLE001
            logger.exception("写入合成阶段日志失败")
        synthesis_task = TaskFactory.create_synthesis_task(
            video_path, subtitle_path, need_next_task=True, task_id=task_id
        )
        self._current_task_id = None  # 流程结束
        self._single_task_id = None
        try:
            self._single_output_path = str(getattr(synthesis_task, "output_path", "") or "")
        except Exception:  # noqa: BLE001
            self._single_output_path = ""
        self.video_synthesis_interface.set_task(synthesis_task)
        self.video_synthesis_interface.process()
        try:
            thread = getattr(
                self.video_synthesis_interface, "video_synthesis_thread", None
            )
            if thread is not None:
                thread.finished.connect(lambda *_: self._complete_single_job(job_id))
                # r13：报错进入自动重试（最多 3 次），从合成阶段重新启动
                thread.error.connect(lambda *_: self._on_single_stage_error(job_id, "synthesis"))
        except Exception:  # noqa: BLE001
            logger.debug("挂接合成结果信号失败", exc_info=True)
        self.stackedWidget.setCurrentWidget(self.video_synthesis_interface)
        self.pivot.setCurrentItem("VideoSynthesisInterface")

    def resume_job(self, job) -> bool:
        """根据任务日志恢复上次异常退出时的单文件流水线。返回是否成功重新启动。"""
        payload = dict(getattr(job, "payload", {}) or {})
        stage = getattr(job, "stage", "") or ""
        job_id = job.id
        try:
            self._reset_single_retry()
            if stage == job_journal.STAGE_SYNTHESIS:
                video_path = payload.get("video_path")
                subtitle_path = payload.get("subtitle_path")
                if (
                    video_path
                    and subtitle_path
                    and os.path.exists(video_path)
                    and os.path.exists(subtitle_path)
                ):
                    self._single_original_file = payload.get("original_file") or video_path
                    self._single_transcript_path = payload.get("file_path") or ""
                    self._single_task_id = payload.get("task_id") or generate_task_id()
                    self.switch_to_video_synthesis(
                        video_path, subtitle_path, job_id=job_id
                    )
                    return True
            if stage in (job_journal.STAGE_SUBTITLE, job_journal.STAGE_SYNTHESIS):
                transcript_path = payload.get("file_path")
                video_path = payload.get("video_path")
                if (
                    transcript_path
                    and video_path
                    and os.path.exists(transcript_path)
                    and os.path.exists(video_path)
                ):
                    self._single_original_file = payload.get("original_file") or video_path
                    self._single_transcript_path = transcript_path
                    self._single_task_id = payload.get("task_id") or generate_task_id()
                    self.switch_to_subtitle_optimization(
                        transcript_path, video_path, job_id=job_id
                    )
                    return True
            original = payload.get("original_file") or payload.get("file_path")
            if original and os.path.exists(original):
                self.switch_to_transcription(original, job_id=job_id)
                return True
        except Exception:  # noqa: BLE001
            logger.exception("恢复未完成任务失败: %s", job_id)
        try:
            job_journal.finish_job(job_id, "failed")
        except Exception:  # noqa: BLE001
            logger.exception("标记恢复失败任务出错")
        return False

    def addSubInterface(self, widget, objectName, text):
        # 添加子界面到堆叠控件和分段控件
        widget.setObjectName(objectName)
        self.stackedWidget.addWidget(widget)
        self.pivot.addItem(
            routeKey=objectName,
            text=text,
            onClick=lambda: self.stackedWidget.setCurrentWidget(widget),
        )

    def onCurrentIndexChanged(self, index):
        # 当堆叠控件的当前索引改变时，更新分段控件的当前项
        widget = self.stackedWidget.widget(index)
        if widget:
            self.pivot.setCurrentItem(widget.objectName())

    def closeEvent(self, event):
        # r13：关闭时停掉待执行的报错重试定时器，避免回调落到已销毁的界面
        try:
            self._cancel_single_retry_timer()
        except Exception:  # noqa: BLE001
            pass
        # 关闭事件，关闭所有子界面
        self.task_creation_interface.close()
        self.transcription_interface.close()
        self.subtitle_optimization_interface.close()
        self.video_synthesis_interface.close()
        super().closeEvent(event)
