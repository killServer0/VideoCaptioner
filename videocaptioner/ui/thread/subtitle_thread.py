import os
import threading
from pathlib import Path
from typing import List

from PyQt5.QtCore import QThread, pyqtSignal

from videocaptioner.core.asr.asr_data import ASRData
from videocaptioner.core.entities import (
    SubtitleConfig,
    SubtitleLayoutEnum,
    SubtitleProcessData,
    SubtitleTask,
    TranslatorServiceEnum,
)
from videocaptioner.core.llm.check_llm import check_llm_connection
from videocaptioner.core.llm.context import (
    clear_task_context,
    generate_task_id,
    set_task_context,
    update_stage,
)
from videocaptioner.core.llm.public_service import (
    PublicQuotaExceeded,
    default_usage_store,
)
from videocaptioner.core.optimize.optimize import SubtitleOptimizer
from videocaptioner.core.split.split import SubtitleSplitter
from videocaptioner.core.translate.factory import TranslatorFactory
from videocaptioner.core.translate.types import TranslatorType
from videocaptioner.core.utils.cancel import (
    TaskCancelledError,
    clear_cancel_event,
    set_cancel_event,
)
from videocaptioner.core.utils.logger import setup_logger

SERVICE_TO_TYPE = {
    TranslatorServiceEnum.OPENAI: TranslatorType.OPENAI,
    TranslatorServiceEnum.GOOGLE: TranslatorType.GOOGLE,
    TranslatorServiceEnum.BING: TranslatorType.BING,
    TranslatorServiceEnum.DEEPLX: TranslatorType.DEEPLX,
}

logger = setup_logger("subtitle_optimization_thread")


def create_translator_from_config(
    config: SubtitleConfig,
    custom_prompt: str = "",
    callback=None,
):
    """根据 SubtitleConfig 创建翻译器"""
    translator_service = config.translator_service
    if translator_service not in SERVICE_TO_TYPE:
        raise ValueError(f"不支持的翻译服务: {translator_service}")

    if translator_service == TranslatorServiceEnum.DEEPLX:
        os.environ["DEEPLX_ENDPOINT"] = config.deeplx_endpoint or ""

    return TranslatorFactory.create_translator(
        translator_type=SERVICE_TO_TYPE[translator_service],
        thread_num=config.thread_num,
        batch_num=config.batch_size,
        target_language=config.target_language,
        model=config.llm_model or "",
        custom_prompt=custom_prompt,
        is_reflect=config.need_reflect,
        update_callback=callback,
    )


class SubtitleThread(QThread):
    finished = pyqtSignal(str, str)
    progress = pyqtSignal(int, str)
    update = pyqtSignal(dict)
    update_all = pyqtSignal(dict)
    error = pyqtSignal(str)

    def __init__(self, task: SubtitleTask):
        super().__init__()
        self.task: SubtitleTask = task
        self.subtitle_length = 0
        self.finished_subtitle_length = 0
        self.custom_prompt_text = ""
        self.optimizer = None
        # 协作式取消：批量调度器可注入共享的 threading.Event
        self.cancel_event = threading.Event()

    def set_cancel_event(self, event: threading.Event) -> None:
        """让本线程响应外部的取消事件（批量取消用）。"""
        self.cancel_event = event

    def _check_cancelled(self) -> None:
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise TaskCancelledError("任务已取消")

    def set_custom_prompt_text(self, text: str):
        self.custom_prompt_text = text

    def _setup_llm_config(self) -> SubtitleConfig:
        """验证 LLM 配置并设置环境变量，返回 SubtitleConfig"""
        config = self.task.subtitle_config
        if not config:
            raise Exception(self.tr("LLM API 未配置, 请检查LLM配置"))
        if config.base_url and config.api_key and config.llm_model:
            success, message = check_llm_connection(
                config.base_url,
                config.api_key,
                config.llm_model,
            )
            if not success:
                raise Exception(f"{self.tr('LLM API 测试失败: ')}{message or ''}")
            os.environ["OPENAI_BASE_URL"] = config.base_url
            os.environ["OPENAI_API_KEY"] = config.api_key
            return config
        else:
            raise Exception(self.tr("LLM API 未配置, 请检查LLM配置"))

    def run(self):
        # 设置任务上下文
        task_file = (
            Path(self.task.video_path) if self.task.video_path else Path(self.task.subtitle_path)
        )
        set_task_context(
            task_id=self.task.task_id,
            file_name=task_file.name,
            stage="subtitle",
        )

        set_cancel_event(self.cancel_event)
        try:
            logger.info(f"\n{self.task.subtitle_config.print_config()}")
            self._check_cancelled()

            # 字幕文件路径检查、对断句字幕路径进行定义
            subtitle_path = self.task.subtitle_path
            assert subtitle_path is not None, self.tr("字幕文件路径为空")

            subtitle_config = self.task.subtitle_config
            assert subtitle_config is not None, self.tr("字幕配置为空")

            asr_data = ASRData.from_subtitle_file(subtitle_path)

            # 1. 分割成字词级时间戳（对于非断句字幕且开启分割选项）
            if subtitle_config.need_split and not asr_data.is_word_timestamp():
                asr_data.split_to_word_segments()
                self.update_all.emit(asr_data.to_json())

            # 改版默认开启自动换行（need_split=True），但断句本身不强制要求可用的 LLM：
            # - 只有需要 LLM 的“字幕校正/LLM 翻译”才必须通过配置校验；
            # - 只勾了自动换行（或 PUBLIC 端点不可用）时，自动降级为本地规则断句，仍会换行并按时间戳分配。
            llm_required = self._llm_hard_required(subtitle_config, asr_data)
            split_with_llm = bool(subtitle_config.need_split) and self._has_usable_llm(subtitle_config)
            if llm_required:
                self.progress.emit(2, self.tr("开始验证 LLM 配置..."))
                # 公益模型：先本地预检额度（已用完时不再发送连接探测请求），
                # 验证通过后再扣 1 次每日额度（超出则抛出 PublicQuotaExceeded）。
                if subtitle_config.is_public_service:
                    self._preflight_public_quota()
                subtitle_config = self._setup_llm_config()
                if subtitle_config.is_public_service:
                    self._consume_public_quota()
            elif split_with_llm:
                # 仅自动换行需要 LLM：验证失败/额度用尽不阻断任务，退回本地规则断句并提示。
                try:
                    if subtitle_config.is_public_service:
                        self._preflight_public_quota()
                    subtitle_config = self._setup_llm_config()
                    if subtitle_config.is_public_service:
                        self._consume_public_quota()
                except Exception as exc:
                    logger.warning("LLM 不可用，自动换行改用本地规则断句: %s", exc)
                    split_with_llm = False
                    self.progress.emit(5, self.tr("LLM 不可用，使用本地规则自动换行..."))

            self._check_cancelled()
            # 2. 重新断句（对于字词级字幕）
            if subtitle_config.need_split and (asr_data.is_word_timestamp() or len(asr_data.segments) > 0):
                update_stage("split")
                self.progress.emit(5, self.tr("字幕断句..."))
                logger.info("正在字幕断句...")
                splitter = SubtitleSplitter(
                    thread_num=subtitle_config.thread_num,
                    model=subtitle_config.llm_model,
                    max_word_count_cjk=subtitle_config.max_word_count_cjk,
                    max_word_count_english=subtitle_config.max_word_count_english,
                    split_type=subtitle_config.split_type or "sentence",
                    use_llm=split_with_llm,
                )
                asr_data = splitter.split_subtitle(asr_data)
                self._check_cancelled()
                self.update_all.emit(asr_data.to_json())

            self._check_cancelled()
            # 3. 优化字幕
            context_info = f'The subtitles below are from a file named "{task_file}". Use this context to improve accuracy if needed.\n'
            custom_prompt = context_info + (subtitle_config.custom_prompt_text or "") + "\n"
            self.subtitle_length = len(asr_data.segments)

            if subtitle_config.need_optimize:
                update_stage("optimize")
                self.progress.emit(0, self.tr("优化字幕..."))
                logger.info("正在优化字幕...")
                self.finished_subtitle_length = 0
                if not subtitle_config.llm_model:
                    raise Exception(self.tr("LLM 模型未配置"))
                optimizer = SubtitleOptimizer(
                    thread_num=subtitle_config.thread_num,
                    batch_num=subtitle_config.batch_size,
                    model=subtitle_config.llm_model,
                    custom_prompt=custom_prompt or "",
                    update_callback=self.callback,
                )
                asr_data = optimizer.optimize_subtitle(asr_data)
                self._check_cancelled()
                if subtitle_config.need_remove_punctuation:
                    asr_data.remove_punctuation()
                self.update_all.emit(asr_data.to_json())

            self._check_cancelled()
            # 4. 翻译字幕
            if subtitle_config.need_translate:
                update_stage("translate")
                self.progress.emit(0, self.tr("翻译字幕..."))
                logger.info("正在翻译字幕...")
                self.finished_subtitle_length = 0

                if not subtitle_config.target_language:
                    raise Exception(self.tr("目标语言未配置"))

                translator = create_translator_from_config(
                    subtitle_config, custom_prompt, self.callback
                )

                asr_data = translator.translate_subtitle(asr_data)
                self._check_cancelled()

                # 移除末尾标点符号
                if subtitle_config.need_remove_punctuation:
                    asr_data.remove_punctuation()
                self.update_all.emit(asr_data.to_json())

                # 保存翻译结果(单语、双语)
                if self.task.need_next_task and self.task.video_path:
                    for layout in SubtitleLayoutEnum:
                        save_path = str(
                            Path(self.task.subtitle_path).parent
                            / f"{Path(self.task.video_path).stem}-{layout.value}.srt"
                        )
                        asr_data.save(
                            save_path=save_path,
                            ass_style=subtitle_config.subtitle_style or "",
                            layout=layout,
                        )
                        logger.info(f"翻译字幕保存到：{save_path}")

            # 5. 保存字幕
            asr_data.save(
                save_path=self.task.output_path or "",
                ass_style=subtitle_config.subtitle_style or "",
                layout=subtitle_config.subtitle_layout or SubtitleLayoutEnum.ONLY_TRANSLATE,
            )
            logger.info(f"字幕保存到 {self.task.output_path}")

            # 6. 文件移动与清理
            if self.task.need_next_task and self.task.video_path:
                # 保存srt/ass文件到视频目录（对于全流程任务）
                save_srt_path = (
                    Path(self.task.video_path).parent / f"{Path(self.task.video_path).stem}.srt"
                )
                asr_data.to_srt(
                    save_path=str(save_srt_path),
                    layout=subtitle_config.subtitle_layout,
                )
                save_ass_path = (
                    Path(self.task.video_path).parent / f"{Path(self.task.video_path).stem}.ass"
                )
                asr_data.to_ass(
                    save_path=str(save_ass_path),
                    layout=subtitle_config.subtitle_layout,
                    style_str=subtitle_config.subtitle_style,
                )

            self.progress.emit(100, self.tr("优化完成"))
            logger.info("优化完成")
            self.finished.emit(self.task.video_path, self.task.output_path)

        except TaskCancelledError:
            logger.info("字幕处理任务已取消：%s", self.task.video_path or self.task.subtitle_path)
            self.progress.emit(0, self.tr("已取消"))
        except Exception as e:
            logger.exception(f"字幕处理失败: {str(e)}")
            self.error.emit(str(e))
            self.progress.emit(100, self.tr("字幕处理失败"))
        finally:
            clear_cancel_event()
            clear_task_context()

    def need_llm(self, subtitle_config: SubtitleConfig, asr_data: ASRData):
        return (
            subtitle_config.need_optimize
            or asr_data.is_word_timestamp()
            or (
                subtitle_config.need_translate
                and subtitle_config.translator_service
                not in [
                    TranslatorServiceEnum.DEEPLX,
                    TranslatorServiceEnum.BING,
                    TranslatorServiceEnum.GOOGLE,
                ]
            )
        )

    @staticmethod
    def _llm_hard_required(subtitle_config: SubtitleConfig, asr_data: ASRData) -> bool:
        """True when the task cannot run without a working LLM (optimize or LLM translation)."""
        llm_translate = subtitle_config.need_translate and subtitle_config.translator_service not in [
            TranslatorServiceEnum.DEEPLX,
            TranslatorServiceEnum.BING,
            TranslatorServiceEnum.GOOGLE,
        ]
        return bool(subtitle_config.need_optimize or llm_translate)

    @staticmethod
    def _has_usable_llm(subtitle_config: SubtitleConfig) -> bool:
        """Cheap local check: does the configured provider look usable (no network call)?"""
        try:
            from videocaptioner.core.llm.public_service import is_default_public_endpoint

            base_url = (subtitle_config.base_url or "").strip()
            if subtitle_config.is_public_service and is_default_public_endpoint(base_url):
                # The restored PUBLIC endpoint is no longer reachable; don't pay a network
                # timeout, go straight to local rule-based wrapping.
                return False
            return bool(base_url and subtitle_config.api_key and subtitle_config.llm_model)
        except Exception:
            return False

    def _consume_public_quota(self) -> None:
        """Consume one PUBLIC task unit; raises PublicQuotaExceeded when exhausted."""
        from videocaptioner.ui.common.config import cfg

        limit = int(cfg.public_daily_limit.value)
        try:
            used = default_usage_store().consume(limit)
        except PublicQuotaExceeded:
            logger.warning("PUBLIC daily quota exceeded (limit=%s)", limit)
            raise
        remaining = max(0, limit - used) if limit > 0 else None
        logger.info("PUBLIC task consumed: used=%s limit=%s remaining=%s", used, limit, remaining)

    def _preflight_public_quota(self) -> None:
        """Raise PublicQuotaExceeded if no PUBLIC quota is left today (no LLM request sent)."""
        from videocaptioner.core.llm.public_service import quota_exhausted_message
        from videocaptioner.ui.common.config import cfg

        limit = int(cfg.public_daily_limit.value)
        if default_usage_store().remaining(limit) == 0:
            raise PublicQuotaExceeded(quota_exhausted_message(limit))

    def callback(self, result: List[SubtitleProcessData]):
        if self.cancel_event is not None and self.cancel_event.is_set():
            return
        self.finished_subtitle_length += len(result)
        # 简单计算当前进度（0-100%）
        progress = min(int((self.finished_subtitle_length / max(self.subtitle_length, 1)) * 100), 100)
        self.progress.emit(progress, self.tr("{0}% 处理字幕").format(progress))
        # 转换为字典格式供UI使用
        result_dict = {
            str(data.index): data.translated_text or data.optimized_text or data.original_text
            for data in result
        }
        self.update.emit(result_dict)

    def stop(self):
        """停止所有处理（单任务 UI 的停止按钮：先发协作取消信号，短暂等待后再 terminate）"""
        try:
            try:
                self.cancel_event.set()
            except Exception:
                pass
            # 先停止优化器
            if hasattr(self, "optimizer") and self.optimizer:
                try:
                    self.optimizer.stop()  # type: ignore
                except Exception as e:
                    logger.error(f"停止优化器时出错：{str(e)}")

            # 终止线程
            self.terminate()
            # 等待最多3秒
            if not self.wait(3000):
                logger.warning("线程未能在3秒内正常停止")

            # 发送进度信号
            self.progress.emit(100, self.tr("已终止"))

        except Exception as e:
            logger.error(f"停止线程时出错：{str(e)}")
            self.progress.emit(100, self.tr("终止时发生错误"))


class RetranslateThread(QThread):
    """重新翻译选中行的轻量线程"""

    finished = pyqtSignal(dict)  # {key: translated_text}
    progress = pyqtSignal(int, str)  # (百分比, 状态描述)
    error = pyqtSignal(str)

    def __init__(self, selected_data: dict, subtitle_config: SubtitleConfig, file_name: str = ""):
        """
        selected_data: model._data 中选中的条目，键为行号字符串
        subtitle_config: 当前任务配置
        file_name: 用于日志上下文的文件名
        """
        super().__init__()
        self.selected_data = selected_data
        self.subtitle_config = subtitle_config
        self.file_name = file_name
        self.total = len(selected_data)
        self.done = 0

    def _callback(self, result: List[SubtitleProcessData]):
        self.done += len(result)
        pct = min(int(self.done / self.total * 100), 100)
        self.progress.emit(pct, self.tr("{0}% 翻译中").format(pct))

    def run(self):
        set_task_context(
            task_id=generate_task_id(),
            file_name=self.file_name,
            stage="translate",
        )
        try:
            config = self.subtitle_config
            if not config.target_language:
                raise Exception("目标语言未配置")

            # 设置 LLM 环境变量（LLM 翻译需要）
            if config.translator_service == TranslatorServiceEnum.OPENAI:
                if not (config.base_url and config.api_key and config.llm_model):
                    raise Exception("LLM API 未配置，请检查 LLM 配置")
                os.environ["OPENAI_BASE_URL"] = config.base_url
                os.environ["OPENAI_API_KEY"] = config.api_key
                # 公益模型：重新翻译同样计 1 次任务额度（超限则不再调用 LLM）
                if config.is_public_service:
                    from videocaptioner.ui.common.config import cfg

                    limit = int(cfg.public_daily_limit.value)
                    try:
                        used = default_usage_store().consume(limit)
                    except PublicQuotaExceeded:
                        logger.warning("PUBLIC daily quota exceeded (limit=%s) for retranslation", limit)
                        raise
                    logger.info("PUBLIC retranslation task consumed: used=%s limit=%s", used, limit)

            # 构建仅含选中行的 ASRData
            asr_data = ASRData.from_json(self.selected_data)

            # 创建翻译器并翻译
            translator = create_translator_from_config(config, callback=self._callback)
            asr_data = translator.translate_subtitle(asr_data)

            # 构建 {原始行号: translated_text} 映射
            keys = list(self.selected_data.keys())
            result = {
                keys[i]: seg.translated_text
                for i, seg in enumerate(asr_data.segments)
            }
            self.finished.emit(result)

        except Exception as e:
            logger.exception(f"重新翻译失败: {e}")
            self.error.emit(str(e))
        finally:
            clear_task_context()
