import datetime
import tempfile
import threading
from pathlib import Path

from PyQt5.QtCore import QThread, pyqtSignal

from videocaptioner.core.asr.asr_data import ASRData
from videocaptioner.core.entities import SynthesisTask
from videocaptioner.core.utils.cancel import (
    TaskCancelledError,
    clear_cancel_event,
    set_cancel_event,
)
from videocaptioner.core.utils.logger import setup_logger
from videocaptioner.core.utils.video_utils import add_subtitles, add_subtitles_with_style

logger = setup_logger("video_synthesis_thread")


class VideoSynthesisThread(QThread):
    finished = pyqtSignal(SynthesisTask)
    progress = pyqtSignal(int, str)
    error = pyqtSignal(str)

    def __init__(self, task: SynthesisTask):
        super().__init__()
        self.task = task
        self.cancel_event = threading.Event()
        logger.debug(f"初始化 VideoSynthesisThread，任务: {self.task}")

    def set_cancel_event(self, event: threading.Event) -> None:
        """让本线程响应外部的取消事件（批量取消用）。"""
        self.cancel_event = event

    def _discard_partial_output(self) -> None:
        """取消后清掉本次任务自己刚写出、还没写完的残缺输出文件（ffmpeg 被结束时留下的半截视频）。"""
        out = getattr(self.task, "output_path", None)
        if not out:
            return
        try:
            p = Path(out)
            # 只清理“刚开始写”的本次输出：文件存在且是普通文件就删；ffmpeg -y 本来也会覆盖同名旧文件
            if p.is_file():
                p.unlink(missing_ok=True)
                logger.info("已清理取消任务留下的残缺输出：%s", out)
                # ffmpeg 硬字幕/软字幕同目录可能留下未完成的中间文件（极少见），不动用户其它文件
        except Exception as e:  # noqa: BLE001
            logger.warning("清理残缺输出失败：%s", e)

    def _check_cancelled(self) -> None:
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise TaskCancelledError("任务已取消")

    def run(self):
        set_cancel_event(self.cancel_event)
        try:
            self.task.started_at = datetime.datetime.now()
            config = self.task.synthesis_config
            logger.info(f"\n{config.print_config()}")

            video_file = self.task.video_path
            subtitle_file = self.task.subtitle_path
            output_path = self.task.output_path

            if not config.need_video:
                logger.info("不需要合成视频，跳过")
                self.progress.emit(100, self.tr("合成完成"))
                self.finished.emit(self.task)
                return

            logger.info(f"开始合成视频: {video_file}")
            self._check_cancelled()
            self.progress.emit(5, self.tr("正在合成"))

            if not video_file:
                raise ValueError(self.tr("视频路径为空"))
            if not subtitle_file:
                raise ValueError(self.tr("字幕路径为空"))
            if not output_path:
                raise ValueError(self.tr("输出路径为空"))

            video_quality = config.video_quality
            crf = video_quality.get_crf()
            preset = video_quality.get_preset()

            # 读取字幕数据
            asr_data = ASRData.from_subtitle_file(subtitle_file)

            if config.soft_subtitle:
                # 软字幕：转为 SRT 后内嵌
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    suffix=".srt",
                    delete=False,
                    encoding="utf-8",
                    prefix="VideoCaptioner_soft_",
                ) as f:
                    srt_content = asr_data.to_srt(layout=config.subtitle_layout)
                    f.write(srt_content)
                    temp_srt_path = f.name

                try:
                    add_subtitles(
                        video_file,
                        temp_srt_path,
                        output_path,
                        crf=crf,
                        preset=preset,
                        soft_subtitle=True,
                        progress_callback=self.progress_callback,
                    )
                finally:
                    Path(temp_srt_path).unlink(missing_ok=True)

            else:
                # 硬字幕：使用样式配置渲染
                add_subtitles_with_style(
                    video_path=video_file,
                    asr_data=asr_data,
                    output_path=output_path,
                    render_mode=config.render_mode,
                    subtitle_layout=config.subtitle_layout,
                    ass_style=config.ass_style,
                    rounded_style=config.rounded_style,
                    crf=crf,
                    preset=preset,
                    progress_callback=self.progress_callback,
                )

            self._check_cancelled()
            self.progress.emit(100, self.tr("合成完成"))
            logger.info(f"视频合成完成，保存路径: {output_path}")
            self.finished.emit(self.task)

        except TaskCancelledError:
            logger.info("视频合成任务已取消：%s", self.task.video_path)
            self._discard_partial_output()
            self.progress.emit(0, self.tr("已取消"))
        except Exception as e:
            logger.exception(f"视频合成失败: {e}")
            self.error.emit(str(e))
            self.progress.emit(100, self.tr("视频合成失败"))
        finally:
            clear_cancel_event()

    def progress_callback(self, value, message):
        if self.cancel_event is not None and self.cancel_event.is_set():
            return
        progress = int(5 + int(value) / 100 * 95)
        logger.debug(f"合成进度: {progress}% - {message}")
        self.progress.emit(progress, str(progress) + "% " + message)
