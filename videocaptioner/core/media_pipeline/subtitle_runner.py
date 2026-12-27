"""字幕步骤：复用 VideoCaptioner 现有核心（ASR、断句换行、可选 LLM 优化/翻译）产出 SRT + ASS。

不依赖 Qt 控件，配置从 GUI 的 ``cfg``（qfluentwidgets QConfig）与 ``TaskFactory`` 读取，
与主界面「设置」页共享同一套模型/语言/断行参数。
"""

from __future__ import annotations

import os
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from ..asr.asr_data import ASRData
from ..entities import (
    SubtitleConfig,
    SubtitleLayoutEnum,
    TranscribeConfig,
)
from ..utils.cancel import TaskCancelledError, clear_cancel_event, set_cancel_event
from ..utils.logger import setup_logger
from .media import probe_video
from .models import ErrorKind, PipelineError, SubtitleOutcome

logger = setup_logger("media_pipeline.subtitle")


@dataclass
class SubtitleOptions:
    style_name: str = "default"
    language: str = ""  # "" = 自动
    layout: str = "原文在上"
    use_llm: bool = False
    optimize: bool = False
    translate: bool = False


def _layout_from_cn(text: str) -> SubtitleLayoutEnum:
    for item in SubtitleLayoutEnum:
        if item.value == text:
            return item
    return SubtitleLayoutEnum.ORIGINAL_ON_TOP


def build_transcribe_config() -> TranscribeConfig:
    """按 GUI 设置页当前转录引擎构造 TranscribeConfig（B 接口默认，无需本地模型）。"""
    from videocaptioner.config import MODEL_PATH
    from videocaptioner.ui.common.config import cfg

    return TranscribeConfig(
        transcribe_model=cfg.transcribe_model.value,
        transcribe_language="",
        need_word_time_stamp=True,
        output_format=None,
        use_asr_cache=True,
        whisper_model=cfg.whisper_model.value,
        whisper_api_key=cfg.whisper_api_key.value,
        whisper_api_base=cfg.whisper_api_base.value,
        whisper_api_model=cfg.whisper_api_model.value,
        whisper_api_prompt=cfg.whisper_api_prompt.value,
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


def _transcribe_video(video: Path, progress=None, cancel: Optional[threading.Event] = None) -> ASRData:
    from ..asr import transcribe
    from ..utils.video_utils import video2audio

    mf = probe_video(video)
    if mf.video_codec and not mf.has_audio:
        raise PipelineError(f"视频没有音频轨，无法转写：{video.name}", ErrorKind.FAILED)
    tmp_wav = Path(tempfile.gettempdir()) / f"vc_mp_{os.getpid()}_{abs(hash(str(video))) % 100000}.wav"
    try:
        if cancel is not None:
            set_cancel_event(cancel)
        if progress:
            progress(1, "提取音频…")
        ok = video2audio(str(video), output=str(tmp_wav), audio_track_index=0)
        if not ok or not tmp_wav.is_file() or tmp_wav.stat().st_size == 0:
            raise PipelineError(f"音频提取失败：{video.name}")
        config = build_transcribe_config()
        if progress:
            progress(3, f"语音识别（{config.transcribe_model.value if config.transcribe_model else '默认'}）…")

        def cb(pct, msg=""):
            if progress:
                progress(max(3, min(70, int(pct * 0.67) + 3)), msg or "识别中…")

        data = transcribe(str(tmp_wav), config, callback=cb)
        return data
    finally:
        clear_cancel_event()
        try:
            if tmp_wav.exists():
                tmp_wav.unlink()
        except OSError:
            pass


def _split_type_for_llm(value) -> str:
    """设置页 ``split_type`` 是中文取值的枚举（"句子分段"/"语义分段"），而 SubtitleSplitter 要
    "sentence"/"semantic"。旧代码直接把枚举的 .value 传进去 → 一勾「LLM 优化/翻译」就抛
    ValueError: Invalid split_type: '句子分段'，整条流水线必失败。这里统一转成接口要的字符串。"""
    text = str(getattr(value, "value", value) or "sentence")
    lowered = text.strip().lower()
    if lowered in ("semantic", "语义", "语义分段"):
        return "semantic"
    if lowered in ("sentence", "句子", "句子分段"):
        return "sentence"
    return "sentence"


def _wrap_and_style(asr_data: ASRData, options: SubtitleOptions, cancel: Optional[threading.Event] = None) -> ASRData:
    """断句换行（默认本地规则，不调 LLM）；可选 LLM 优化/翻译（跟随设置页）。"""
    from videocaptioner.ui.common.config import cfg

    from ..optimize.optimize import SubtitleOptimizer
    from ..split.split import SubtitleSplitter

    use_llm = bool(options.use_llm and (options.optimize or options.translate))
    llm_thread_num = 1
    llm_batch = 10
    if use_llm:
        from videocaptioner.ui.task_factory import TaskFactory

        llm = TaskFactory.resolve_llm_settings()
        base_url, api_key, llm_model = llm["base_url"], llm["api_key"], llm["llm_model"]
        if not (base_url and api_key and llm_model):
            raise PipelineError("已启用 LLM 优化/翻译，但设置页未配置可用的 LLM（base_url / api_key / model）")
        os.environ["OPENAI_BASE_URL"] = base_url
        os.environ["OPENAI_API_KEY"] = api_key
        llm_thread_num = int(llm.get("thread_num") or 1)
        llm_batch = int(llm.get("batch_size") or 10)
        # 用 LLM 断句/换行（与设置页「LLM 自动断句」一致）；接口只认 sentence / semantic
        splitter = SubtitleSplitter(
            thread_num=llm_thread_num, model=llm_model,
            max_word_count_cjk=cfg.max_word_count_cjk.value,
            max_word_count_english=cfg.max_word_count_english.value,
            split_type=_split_type_for_llm(cfg.split_type.value),
            use_llm=True,
        )
    else:
        llm_model = ""
        splitter = SubtitleSplitter(
            thread_num=1, model="", max_word_count_cjk=cfg.max_word_count_cjk.value,
            max_word_count_english=cfg.max_word_count_english.value,
            split_type="sentence", use_llm=False,
        )
    try:
        asr_data = splitter.split_subtitle(asr_data)
    finally:
        try:
            splitter.stop()
        except Exception:  # noqa: BLE001
            pass
    if cancel is not None and cancel.is_set():
        raise TaskCancelledError("任务已取消")
    if use_llm and options.optimize:
        optimizer = SubtitleOptimizer(thread_num=llm_thread_num, batch_num=llm_batch, model=llm_model, custom_prompt="")
        try:
            asr_data = optimizer.optimize_subtitle(asr_data)
        finally:
            try:
                optimizer.stop()
            except Exception:  # noqa: BLE001
                pass
    if use_llm and options.translate:
        from videocaptioner.core.entities import TranslatorServiceEnum
        from videocaptioner.ui.thread.subtitle_thread import create_translator_from_config

        service = cfg.translator_service.value
        if isinstance(service, str):
            try:
                service = TranslatorServiceEnum(service)
            except ValueError:
                pass
        sub_cfg = SubtitleConfig(
            base_url=base_url, api_key=api_key, llm_model=llm_model,
            deeplx_endpoint=cfg.deeplx_endpoint.value, translator_service=service,
            need_reflect=bool(cfg.need_reflect_translate.value),
            # 与优化/断句一致：用 resolve_llm_settings 给出的并发（公益模型会被钳到上限）
            thread_num=llm_thread_num, batch_size=llm_batch,
            target_language=cfg.target_language.value,
        )
        # 跟随设置页所选的翻译器：必应/谷歌免费；LLM 大模型翻译复用同一套 OpenAI 兼容配置
        # （base_url / api_key 已按设置页解析并写入环境变量）；DeepLX 用设置页里的 Endpoint。
        supported = {
            TranslatorServiceEnum.BING,
            TranslatorServiceEnum.GOOGLE,
            TranslatorServiceEnum.OPENAI,
            TranslatorServiceEnum.DEEPLX,
        }
        if service in supported:
            translator = create_translator_from_config(sub_cfg)
            asr_data = translator.translate_subtitle(asr_data)
        else:
            raise PipelineError(f"流水线暂不支持设置页里的翻译服务：{service!r}；请改选必应/谷歌/LLM/DeepLX，或取消勾选 LLM 优化/翻译")
    return asr_data


def generate_subtitles(video: Path, options: SubtitleOptions, progress: Optional[Callable[[int, str], None]] = None, cancel: Optional[threading.Event] = None) -> SubtitleOutcome:
    """对一个视频：识别 → 断句换行 → 可选 LLM → 写 <stem>.srt 与 <stem>.ass。"""
    from ..subtitle.style_manager import load_style

    video = Path(video)
    if progress:
        progress(0, "开始语音识别…")
    asr_data = _transcribe_video(video, progress=progress, cancel=cancel)
    if not asr_data or not len(asr_data):
        raise PipelineError(f"未识别到任何语音内容：{video.name}")
    if progress:
        progress(72, "字幕断句/自动换行…")
    asr_data = _wrap_and_style(asr_data, options, cancel=cancel)
    if cancel is not None and cancel.is_set():
        raise TaskCancelledError("任务已取消")
    layout = _layout_from_cn(options.layout)
    style = load_style(options.style_name, mode="ass") if options.style_name else None
    style_str = style.to_ass_string() if style is not None else None
    srt_path = video.with_suffix(".srt")
    ass_path = video.with_suffix(".ass")
    asr_data.to_srt(save_path=str(srt_path), layout=layout)
    asr_data.to_ass(save_path=str(ass_path), layout=layout, style_str=style_str)
    if progress:
        progress(100, f"字幕完成：{len(asr_data.segments)} 条")
    used_llm = bool(options.use_llm and (options.optimize or options.translate))
    return SubtitleOutcome(srt_path=str(srt_path), ass_path=str(ass_path), segments=len(asr_data.segments), used_llm=used_llm)
