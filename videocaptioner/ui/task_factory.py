import datetime
from pathlib import Path
from typing import Optional

from videocaptioner.config import MODEL_PATH
from videocaptioner.core.entities import (
    LANGUAGES,
    FullProcessTask,
    LLMServiceEnum,
    SplitTypeEnum,
    SubtitleConfig,
    SubtitleTask,
    SynthesisConfig,
    SynthesisTask,
    TranscribeConfig,
    TranscribeTask,
    TranscriptAndSubtitleTask,
)
from videocaptioner.ui.common.config import cfg


class TaskFactory:
    """任务工厂类，用于创建各种类型的任务"""

    @staticmethod
    def resolve_llm_settings() -> dict:
        """Resolve the effective LLM endpoint/key/model and concurrency.

        Restores the v1.3.3 "软件公益模型" provider: its base URL, API key and
        model come from editable ``public_*`` config items.  When the selected
        service is PUBLIC *and* still points at the configured public endpoint,
        the user's thread/batch values are clamped to the PUBLIC caps.
        """
        from videocaptioner.core.llm.old_day_channel import read_dsh_gateway_key
        from videocaptioner.core.llm.public_service import (
            effective_public_limits,
            is_default_public_endpoint,
        )

        current_service = cfg.llm_service.value
        service_table = {
            LLMServiceEnum.OPENAI: (cfg.openai_api_base, cfg.openai_api_key, cfg.openai_model),
            LLMServiceEnum.SILICON_CLOUD: (cfg.silicon_cloud_api_base, cfg.silicon_cloud_api_key, cfg.silicon_cloud_model),
            LLMServiceEnum.DEEPSEEK: (cfg.deepseek_api_base, cfg.deepseek_api_key, cfg.deepseek_model),
            LLMServiceEnum.OLLAMA: (cfg.ollama_api_base, cfg.ollama_api_key, cfg.ollama_model),
            LLMServiceEnum.LM_STUDIO: (cfg.lm_studio_api_base, cfg.lm_studio_api_key, cfg.lm_studio_model),
            LLMServiceEnum.GEMINI: (cfg.gemini_api_base, cfg.gemini_api_key, cfg.gemini_model),
            LLMServiceEnum.CHATGLM: (cfg.chatglm_api_base, cfg.chatglm_api_key, cfg.chatglm_model),
            LLMServiceEnum.PUBLIC: (cfg.public_api_base, cfg.public_api_key, cfg.public_model),
            LLMServiceEnum.OLD_DAY: (cfg.old_day_api_base, cfg.old_day_api_key, cfg.old_day_model),
        }
        pair = service_table.get(current_service)
        if pair is None:
            base_url = api_key = llm_model = ""
            is_public = False
        else:
            base_url, api_key, llm_model = (item.value for item in pair)
            is_public = current_service == LLMServiceEnum.PUBLIC and is_default_public_endpoint(
                str(base_url)
            )
            if current_service == LLMServiceEnum.OLD_DAY:
                # 旧日专用通道：密钥属于本机 DSH，不预置在应用配置里。
                # 用户没在设置页填时，自动按环境变量 / $DSH_HOME/openai-gateway/api-key 读取。
                if not str(api_key or "").strip():
                    api_key = read_dsh_gateway_key() or ""

        thread_num = int(cfg.thread_num.value)
        batch_size = int(cfg.batch_size.value)
        if is_public:
            thread_num, batch_size = effective_public_limits(
                thread_num,
                batch_size,
                int(cfg.public_thread_num.value),
                int(cfg.public_batch_size.value),
            )
        return {
            "base_url": base_url,
            "api_key": api_key,
            "llm_model": llm_model,
            "is_public_effective": is_public,
            "thread_num": thread_num,
            "batch_size": batch_size,
        }

    @staticmethod
    def get_ass_style(style_name: str) -> str:
        """获取 ASS 字幕样式内容 (via style_manager, JSON-first with .txt fallback)"""
        from videocaptioner.core.subtitle.style_manager import load_style

        style = load_style(style_name)
        if style is not None:
            return style.to_ass_string()
        return ""

    @staticmethod
    def get_rounded_style() -> dict:
        """获取圆角背景样式配置 (from UI cfg overrides)"""
        return {
            "font_name": cfg.rounded_bg_font_name.value,
            "font_size": cfg.rounded_bg_font_size.value,
            "bg_color": cfg.rounded_bg_color.value,
            "text_color": cfg.rounded_bg_text_color.value,
            "corner_radius": cfg.rounded_bg_corner_radius.value,
            "padding_h": cfg.rounded_bg_padding_h.value,
            "padding_v": cfg.rounded_bg_padding_v.value,
            "margin_bottom": cfg.rounded_bg_margin_bottom.value,
            "line_spacing": cfg.rounded_bg_line_spacing.value,
            "letter_spacing": cfg.rounded_bg_letter_spacing.value,
        }

    @staticmethod
    def create_transcribe_task(
        file_path: str,
        need_next_task: bool = False,
        task_id: Optional[str] = None,
    ) -> TranscribeTask:
        """创建转录任务"""
        # 获取文件名
        file_name = Path(file_path).stem

        # 构建输出路径
        if need_next_task:
            # 改版默认：need_split 默认开启 → ASR 请求词级时间戳（字幕自动换行依赖它）。
            need_word_time_stamp = bool(cfg.need_split.value)
            output_path = str(
                Path(cfg.work_dir.value)
                / file_name
                / "subtitle"
                / f"【原始字幕】{file_name}-{cfg.transcribe_model.value.value}-{cfg.transcribe_language.value.value}.srt"
            )
        else:
            need_word_time_stamp = False
            output_path = str(Path(file_path).parent / f"{file_name}.srt")

        config = TranscribeConfig(
            transcribe_model=cfg.transcribe_model.value,
            transcribe_language=LANGUAGES[cfg.transcribe_language.value.value],
            need_word_time_stamp=need_word_time_stamp,
            output_format=cfg.transcribe_output_format.value,
            use_asr_cache=cfg.use_asr_cache.value,
            # Whisper Cpp 配置
            whisper_model=cfg.whisper_model.value,
            # Whisper API 配置
            whisper_api_key=cfg.whisper_api_key.value,
            whisper_api_base=cfg.whisper_api_base.value,
            whisper_api_model=cfg.whisper_api_model.value,
            whisper_api_prompt=cfg.whisper_api_prompt.value,
            # Faster Whisper 配置
            faster_whisper_program=cfg.faster_whisper_program.value,
            faster_whisper_model=cfg.faster_whisper_model.value,
            faster_whisper_model_dir=str(MODEL_PATH),
            faster_whisper_device=cfg.faster_whisper_device.value,
            faster_whisper_vad_filter=cfg.faster_whisper_vad_filter.value,
            faster_whisper_vad_threshold=cfg.faster_whisper_vad_threshold.value,
            faster_whisper_vad_method=cfg.faster_whisper_vad_method.value,
            faster_whisper_ff_mdx_kim2=cfg.faster_whisper_ff_mdx_kim2.value,
            faster_whisper_one_word=cfg.faster_whisper_one_word.value,
            faster_whisper_prompt=cfg.faster_whisper_prompt.value,
        )

        task = TranscribeTask(
            queued_at=datetime.datetime.now(),
            file_path=file_path,
            output_path=output_path,
            transcribe_config=config,
            need_next_task=need_next_task,
        )
        if task_id:
            task.task_id = task_id
        return task

    @staticmethod
    def create_subtitle_task(
        file_path: str,
        video_path: Optional[str] = None,
        need_next_task: bool = False,
        task_id: Optional[str] = None,
    ) -> SubtitleTask:
        """创建字幕任务"""
        output_name = (
            Path(file_path).stem.replace("【原始字幕】", "").replace("【下载字幕】", "")
        )
        # 只在需要翻译时添加翻译服务后缀
        suffix = (
            f"-{cfg.translator_service.value.value}" if cfg.need_translate.value else ""
        )

        if need_next_task:
            output_path = str(
                Path(file_path).parent / f"【样式字幕】{output_name}{suffix}.ass"
            )
        else:
            output_path = str(
                Path(file_path).parent / f"【字幕】{output_name}{suffix}.srt"
            )

        # 根据当前选择的LLM服务获取对应的配置（含公开公益模型与并发上限）
        llm = TaskFactory.resolve_llm_settings()
        base_url = llm["base_url"]
        api_key = llm["api_key"]
        llm_model = llm["llm_model"]

        config = SubtitleConfig(
            # 翻译配置
            base_url=base_url,
            api_key=api_key,
            llm_model=llm_model,
            deeplx_endpoint=cfg.deeplx_endpoint.value,
            # 翻译服务
            translator_service=cfg.translator_service.value,
            # 字幕处理
            need_reflect=cfg.need_reflect_translate.value,
            need_translate=cfg.need_translate.value,
            need_optimize=cfg.need_optimize.value,
            thread_num=llm["thread_num"],
            batch_size=llm["batch_size"],
            is_public_service=llm["is_public_effective"],
            split_type=(
                "semantic"
                if cfg.split_type.value == SplitTypeEnum.SEMANTIC
                else "sentence"
            ),
            need_remove_punctuation=cfg.needs_remove_punctuation.value,
            # 字幕布局、样式
            subtitle_layout=cfg.subtitle_layout.value,  # Now returns SubtitleLayoutEnum
            subtitle_style=TaskFactory.get_ass_style(cfg.subtitle_style_name.value),
            # 字幕分割
            max_word_count_cjk=cfg.max_word_count_cjk.value,
            max_word_count_english=cfg.max_word_count_english.value,
            need_split=cfg.need_split.value,
            # 字幕翻译
            target_language=cfg.target_language.value,
            # 字幕提示
            custom_prompt_text=cfg.custom_prompt_text.value,
        )

        task = SubtitleTask(
            queued_at=datetime.datetime.now(),
            subtitle_path=file_path,
            video_path=video_path,
            output_path=output_path,
            subtitle_config=config,
            need_next_task=need_next_task,
        )
        if task_id:
            task.task_id = task_id
        return task

    @staticmethod
    def create_synthesis_task(
        video_path: str,
        subtitle_path: str,
        need_next_task: bool = False,
        task_id: Optional[str] = None,
    ) -> SynthesisTask:
        """创建视频合成任务"""
        output_path = str(
            Path(video_path).parent / f"【卡卡】{Path(video_path).stem}.mp4"
        )

        # 只有启用样式时才传入样式配置
        use_style = cfg.use_subtitle_style.value
        config = SynthesisConfig(
            need_video=cfg.need_video.value,
            soft_subtitle=cfg.soft_subtitle.value,
            render_mode=cfg.subtitle_render_mode.value,
            video_quality=cfg.video_quality.value,
            subtitle_layout=cfg.subtitle_layout.value,
            ass_style=TaskFactory.get_ass_style(cfg.subtitle_style_name.value) if use_style else "",
            rounded_style=TaskFactory.get_rounded_style() if use_style else None,
        )

        task = SynthesisTask(
            queued_at=datetime.datetime.now(),
            video_path=video_path,
            subtitle_path=subtitle_path,
            output_path=output_path,
            synthesis_config=config,
            need_next_task=need_next_task,
        )
        if task_id:
            task.task_id = task_id
        return task

    @staticmethod
    def create_transcript_and_subtitle_task(
        file_path: str,
        output_path: Optional[str] = None,
        transcribe_config: Optional[TranscribeConfig] = None,
        subtitle_config: Optional[SubtitleConfig] = None,
    ) -> TranscriptAndSubtitleTask:
        """创建转录和字幕任务"""
        if output_path is None:
            output_path = str(
                Path(file_path).parent / f"{Path(file_path).stem}_processed.srt"
            )

        return TranscriptAndSubtitleTask(
            queued_at=datetime.datetime.now(),
            file_path=file_path,
            output_path=output_path,
        )

    @staticmethod
    def create_full_process_task(
        file_path: str,
        output_path: Optional[str] = None,
        transcribe_config: Optional[TranscribeConfig] = None,
        subtitle_config: Optional[SubtitleConfig] = None,
        synthesis_config: Optional[SynthesisConfig] = None,
    ) -> FullProcessTask:
        """创建完整处理任务（转录+字幕+合成）"""
        if output_path is None:
            output_path = str(
                Path(file_path).parent
                / f"{Path(file_path).stem}_final{Path(file_path).suffix}"
            )

        return FullProcessTask(
            queued_at=datetime.datetime.now(),
            file_path=file_path,
            output_path=output_path,
        )
