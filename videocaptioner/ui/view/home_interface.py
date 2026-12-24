import os
import uuid
from typing import Optional

from PyQt5.QtWidgets import QSizePolicy, QStackedWidget, QVBoxLayout, QWidget
from qfluentwidgets import SegmentedWidget

from videocaptioner.core.llm.context import generate_task_id
from videocaptioner.core.utils import job_journal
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
        if self._single_job_id == job_id:
            self._single_job_id = None
            self._single_original_file = ""
            self._single_transcript_path = ""

    def _fail_single_job(self, job_id: str, *_args) -> None:
        """任务报错（不是崩溃）→ 标记失败，避免下次启动反复重试必然失败的任务。"""
        try:
            job_journal.finish_job(job_id, "failed")
        except Exception:  # noqa: BLE001
            logger.exception("写入单任务失败日志失败")
        if self._single_job_id == job_id:
            self._single_job_id = None

    def switch_to_transcription(self, file_path, job_id: Optional[str] = None):
        # 流程开始，生成新的 task_id
        if not job_id:
            job_id = self._new_single_job_id()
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
                thread.error.connect(lambda *_: self._fail_single_job(job_id))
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
                thread.error.connect(lambda *_: self._fail_single_job(job_id))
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
        self.video_synthesis_interface.set_task(synthesis_task)
        self.video_synthesis_interface.process()
        try:
            thread = getattr(
                self.video_synthesis_interface, "video_synthesis_thread", None
            )
            if thread is not None:
                thread.finished.connect(lambda *_: self._complete_single_job(job_id))
                thread.error.connect(lambda *_: self._fail_single_job(job_id))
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
        # 关闭事件，关闭所有子界面
        self.task_creation_interface.close()
        self.transcription_interface.close()
        self.subtitle_optimization_interface.close()
        self.video_synthesis_interface.close()
        super().closeEvent(event)
