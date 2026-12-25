"""r10：让 CLI 读取 GUI 的配置（同一套用户设置）。

GUI 把设置保存在 ``APPDATA_PATH/settings.json``（键为 qfluentwidgets 的 ``Group`` + ``Name``，
值为枚举的中文标签 / 数字 / 布尔等）。CLI 自己的配置是 ``config.toml``（+ 环境变量 + 命令行参数）。
本模块把 GUI 的 settings.json 映射成 CLI 的嵌套配置结构，作为 CLI 配置的最底层用户来源：

    内置默认 → GUI settings.json → CLI config.toml → VIDEOCAPTIONER_* 环境变量 → 命令行参数

因此：
* 用户在软件设置页选过的模型 / 设备 / 翻译服务 / 字幕输出格式 / 视频合成质量与样式等，
  直接运行 ``videocaptioner`` CLI 子命令时同样生效（"和 GUI 读同一套配置"）；
* CLI 需要单独覆盖时照旧用 config.toml / 环境变量 / 命令行参数，优先级更高；
* 设 ``VIDEOCAPTIONER_NO_GUI_SETTINGS=1`` 可关闭这层继承；``VIDEOCAPTIONER_GUI_SETTINGS``
  可指定另一个 settings.json（测试/隔离 profile 用）；
* 找不到 settings.json（如干净 CI 环境）时什么都不做，等同旧行为。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

# qfluentwidgets OptionsConfigItem 的中文标签 → CLI 使用的值
_TRANSCRIBE_MODEL = {
    "B 接口": "bijian",
    "J 接口": "jianying",
    "Whisper [API] ✨": "whisper-api",
    "FasterWhisper ✨": "faster-whisper",
    "WhisperCpp": "whisper-cpp",
}
_TRANSLATOR_SERVICE = {
    "LLM 大模型翻译": "llm",
    "DeepLx 翻译": "deeplx",
    "微软翻译": "bing",
    "谷歌翻译": "google",
}
_LLM_SERVICE = {
    "旧日专用通道": ("old-day", None),
    "软件公益模型": ("public", None),
    "OpenAI 兼容": ("openai", ("OpenAI_API_Base", "OpenAI_API_Key", "OpenAI_Model")),
    "SiliconCloud": ("siliconcloud", ("SiliconCloud_API_Base", "SiliconCloud_API_Key", "SiliconCloud_Model")),
    "DeepSeek": ("deepseek", ("DeepSeek_API_Base", "DeepSeek_API_Key", "DeepSeek_Model")),
    "Ollama": ("ollama", ("Ollama_API_Base", "Ollama_API_Key", "Ollama_Model")),
    "LM Studio": ("lmstudio", ("LmStudio_API_Base", "LmStudio_API_Key", "LmStudio_Model")),
    "Gemini": ("gemini", ("Gemini_API_Base", "Gemini_API_Key", "Gemini_Model")),
    "ChatGLM": ("chatglm", ("ChatGLM_API_Base", "ChatGLM_API_Key", "ChatGLM_Model")),
}
_SPLIT_TYPE = {"语义分段": "semantic", "句子分段": "sentence"}
_VIDEO_QUALITY = {"极高质量": "ultra", "高质量": "high", "中等质量": "medium", "低质量": "low"}
_LAYOUT = {
    "译文在上": "target-above",
    "原文在上": "source-above",
    "仅译文": "target-only",
    "仅原文": "source-only",
}
_RENDER_MODE = {"ASS 样式": "ass", "圆角背景": "rounded"}
_OUTPUT_FORMAT = {"SRT": "srt", "ASS": "ass", "TXT": "txt"}

# GUI TargetLanguage 中文标签 → CLI 接受的 BCP 47 代码（与 cli/commands/subtitle.py 的 _LANG_MAP 对应）
_TARGET_LANGUAGE = {
    "简体中文": "zh-Hans", "繁体中文": "zh-Hant",
    "英语": "en", "英语(美国)": "en-US", "英语(英国)": "en-GB",
    "日本語": "ja", "韩语": "ko", "粤语": "yue",
    "泰语": "th", "越南语": "vi", "印尼语": "id", "马来语": "ms", "菲律宾语": "tl",
    "法语": "fr", "德语": "de", "西班牙语": "es", "西班牙语(拉丁美洲)": "es-419",
    "俄语": "ru", "葡萄牙语": "pt", "葡萄牙语(巴西)": "pt-BR", "葡萄牙语(葡萄牙)": "pt-PT",
    "意大利语": "it", "荷兰语": "nl", "波兰语": "pl", "土耳其语": "tr",
    "希腊语": "el", "捷克语": "cs", "瑞典语": "sv", "丹麦语": "da",
    "芬兰语": "fi", "挪威语": "nb", "匈牙利语": "hu", "罗马尼亚语": "ro",
    "保加利亚语": "bg", "乌克兰语": "uk", "阿拉伯语": "ar",
    "希伯来语": "he", "波斯语": "fa",
}


def gui_settings_path() -> Path:
    """GUI settings.json 的路径（与 GUI 相同的 APPDATA_PATH，可用环境变量覆盖）。"""
    env = os.environ.get("VIDEOCAPTIONER_GUI_SETTINGS", "").strip()
    if env:
        return Path(env)
    from videocaptioner.config import APPDATA_PATH

    return Path(APPDATA_PATH) / "settings.json"


def gui_settings_inheritance_enabled() -> bool:
    return not os.environ.get("VIDEOCAPTIONER_NO_GUI_SETTINGS", "").strip()


def load_gui_settings(path: Optional[Path] = None) -> Dict[str, Any]:
    """读取 GUI settings.json；文件不存在/损坏/被禁用时返回空 dict。"""
    if path is None and not gui_settings_inheritance_enabled():
        return {}
    # 单元测试里默认不读取仓库 AppData 的 settings.json（保证测试确定性）；
    # 测继承行为时显式传 path 或 VIDEOCAPTIONER_GUI_SETTINGS。
    if path is None and os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("VIDEOCAPTIONER_GUI_SETTINGS"):
        return {}
    target = Path(path) if path is not None else gui_settings_path()
    try:
        if not target.is_file():
            return {}
        data = json.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 - 坏文件按没有处理，不影响 CLI
        return {}


def _safe_int(value: Any) -> int | None:
    """r11：GUI settings.json 可能被手改/损坏成非法类型；跳过坏字段而不是让整个 CLI 崩。"""
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _safe_bool(value: Any, default: bool = True) -> bool:
    """把 GUI 里的布尔（或损坏成 "false"/0 的字符串/数字）安全转成 bool。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        raw = value.strip().lower()
        if raw in ("true", "1", "yes", "on"):
            return True
        if raw in ("false", "0", "no", "off"):
            return False
    return default


def _safe_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _section(gui: dict, name: str) -> dict:
    value = gui.get(name)
    return value if isinstance(value, dict) else {}


def map_gui_settings(gui: Dict[str, Any]) -> Dict[str, Any]:
    """把 GUI settings.json 的 dict 映射为 CLI 的嵌套覆盖配置（只映射能识别/可用的键）。"""
    out: Dict[str, Any] = {}

    def put(dotted: str, value: Any) -> None:
        if value is None:
            return
        keys = dotted.split(".")
        cur = out
        for key in keys[:-1]:
            cur = cur.setdefault(key, {})
        cur[keys[-1]] = value

    # ---------------- LLM ----------------
    llm = _section(gui, "LLM")
    always = (
        ("OldDay_API_Base", "llm.old_day_api_base"), ("OldDay_API_Key", "llm.old_day_api_key"), ("OldDay_Model", "llm.old_day_model"),
        ("Public_API_Base", "llm.public_api_base"), ("Public_API_Key", "llm.public_api_key"), ("Public_Model", "llm.public_model"),
        ("Public_DailyLimit", "llm.public_daily_limit"), ("Public_ThreadNum", "llm.public_thread_num"), ("Public_BatchSize", "llm.public_batch_size"),
    )
    for gui_key, cli_key in always:
        if gui_key in llm and llm[gui_key] is not None:
            put(cli_key, llm[gui_key])
    service_label = str(llm.get("LLMService") or "").strip()
    if service_label in _LLM_SERVICE:
        service, fields = _LLM_SERVICE[service_label]
        put("llm.service", service)
        if fields is not None:
            base_key, key_key, model_key = fields
            if str(llm.get(base_key) or "").strip():
                put("llm.api_base", str(llm[base_key]).strip())
            if key_key in llm and llm.get(key_key) is not None:
                put("llm.api_key", str(llm.get(key_key) or ""))
            if str(llm.get(model_key) or "").strip():
                put("llm.model", str(llm[model_key]).strip())

    # ---------------- 翻译 ----------------
    trans = _section(gui, "Translate")
    translator_label = str(trans.get("TranslatorServiceEnum") or "").strip()
    if translator_label in _TRANSLATOR_SERVICE:
        put("translate.service", _TRANSLATOR_SERVICE[translator_label])
    if "NeedReflectTranslate" in trans:
        put("translate.reflect", _safe_bool(trans["NeedReflectTranslate"]))
    if "DeeplxEndpoint" in trans:
        put("translate.deeplx_endpoint", str(trans.get("DeeplxEndpoint") or ""))
    if "ThreadNum" in trans:
        v = _safe_int(trans["ThreadNum"])
        if v is not None and v > 0:
            put("subtitle.thread_num", v)
    if "BatchSize" in trans:
        v = _safe_int(trans["BatchSize"])
        if v is not None and v > 0:
            put("subtitle.batch_size", v)

    # ---------------- 字幕处理 ----------------
    sub = _section(gui, "Subtitle")
    if "NeedOptimize" in sub:
        put("subtitle.optimize", _safe_bool(sub["NeedOptimize"]))
    if "NeedSplit" in sub:
        put("subtitle.split", _safe_bool(sub["NeedSplit"]))
    if "NeedTranslate" in sub:
        put("subtitle.translate", _safe_bool(sub["NeedTranslate"]))
    split_label = str(sub.get("SplitType") or "").strip()
    if split_label in _SPLIT_TYPE:
        put("subtitle.split_type", _SPLIT_TYPE[split_label])
    if "NeedsRemovePunctuation" in sub:
        put("subtitle.remove_punctuation", _safe_bool(sub["NeedsRemovePunctuation"]))
    if "MaxWordCountCJK" in sub:
        v = _safe_int(sub["MaxWordCountCJK"])
        if v is not None:
            put("subtitle.max_word_count_cjk", v)
    if "MaxWordCountEnglish" in sub:
        v = _safe_int(sub["MaxWordCountEnglish"])
        if v is not None:
            put("subtitle.max_word_count_english", v)
    if "CustomPromptText" in sub:
        put("subtitle.custom_prompt", str(sub.get("CustomPromptText") or ""))
    target_label = str(sub.get("TargetLanguage") or "").strip()
    if target_label in _TARGET_LANGUAGE:
        put("translate.target_language", _TARGET_LANGUAGE[target_label])

    # ---------------- 转录 ----------------
    tr = _section(gui, "Transcribe")
    model_label = str(tr.get("TranscribeModel") or "").strip()
    if model_label in _TRANSCRIBE_MODEL:
        put("transcribe.asr", _TRANSCRIBE_MODEL[model_label])
    lang_label = str(tr.get("TranscribeLanguage") or "").strip()
    if lang_label:
        if lang_label == "自动检测":
            put("transcribe.language", "auto")
        else:
            try:
                from videocaptioner.core.entities import LANGUAGES

                code = LANGUAGES.get(lang_label)
                if code:
                    put("transcribe.language", code)
            except Exception:  # noqa: BLE001
                pass
    fmt_label = str(tr.get("OutputFormat") or "").strip()
    if fmt_label in _OUTPUT_FORMAT:
        put("output.format", _OUTPUT_FORMAT[fmt_label])
    if "UseASRCache" in tr:
        put("transcribe.use_asr_cache", _safe_bool(tr["UseASRCache"]))

    # ---------------- Whisper API ----------------
    wa = _section(gui, "WhisperAPI")
    if "WhisperApiBase" in wa and str(wa.get("WhisperApiBase") or "").strip():
        put("whisper_api.api_base", str(wa["WhisperApiBase"]).strip())
    if "WhisperApiKey" in wa and str(wa.get("WhisperApiKey") or "").strip():
        put("whisper_api.api_key", str(wa["WhisperApiKey"]).strip())
    if "WhisperApiModel" in wa and str(wa.get("WhisperApiModel") or "").strip():
        put("whisper_api.model", str(wa["WhisperApiModel"]).strip())
    if "WhisperApiPrompt" in wa and str(wa.get("WhisperApiPrompt") or "").strip():
        put("whisper_api.prompt", str(wa["WhisperApiPrompt"]))
    whisper = _section(gui, "Whisper")
    if str(whisper.get("WhisperModel") or "").strip():
        put("transcribe.whisper_cpp.model", str(whisper["WhisperModel"]).strip())

    # ---------------- Faster Whisper ----------------
    fw = _section(gui, "FasterWhisper")
    if str(fw.get("Model") or "").strip():
        put("transcribe.faster_whisper.model", str(fw["Model"]).strip())
    if str(fw.get("Device") or "").strip():
        put("transcribe.faster_whisper.device", str(fw["Device"]).strip())
    if str(fw.get("Program") or "").strip():
        put("transcribe.faster_whisper.program", str(fw["Program"]).strip())
    if str(fw.get("ModelDir") or "").strip():
        put("transcribe.faster_whisper.model_dir", str(fw["ModelDir"]).strip())
    if "VadFilter" in fw:
        put("transcribe.faster_whisper.vad_filter", _safe_bool(fw["VadFilter"]))
    if str(fw.get("VadMethod") or "").strip():
        put("transcribe.faster_whisper.vad_method", str(fw["VadMethod"]).strip())
    if "VadThreshold" in fw:
        v = _safe_float(fw["VadThreshold"])
        if v is not None:
            put("transcribe.faster_whisper.vad_threshold", v)
    if "FfMdxKim2" in fw:
        put("transcribe.faster_whisper.voice_extraction", _safe_bool(fw["FfMdxKim2"]))
    if "OneWord" in fw:
        put("transcribe.faster_whisper.one_word", _safe_bool(fw["OneWord"]))
    if "Prompt" in fw:
        put("transcribe.faster_whisper.prompt", str(fw.get("Prompt") or ""))

    # ---------------- 缓存 ----------------
    cache = _section(gui, "Cache")
    if "CacheEnabled" in cache:
        put("cache.enabled", _safe_bool(cache["CacheEnabled"]))

    # ---------------- 视频合成 / 样式 ----------------
    video = _section(gui, "Video")
    if "NeedVideo" in video:
        put("synthesize.need_video", _safe_bool(video["NeedVideo"]))
    if "SoftSubtitle" in video:
        put("synthesize.subtitle_mode", "soft" if video["SoftSubtitle"] else "hard")
    quality_label = str(video.get("VideoQuality") or "").strip()
    if quality_label in _VIDEO_QUALITY:
        put("synthesize.quality", _VIDEO_QUALITY[quality_label])
    style = _section(gui, "SubtitleStyle")
    layout_label = str(style.get("Layout") or "").strip()
    if layout_label in _LAYOUT:
        put("synthesize.layout", _LAYOUT[layout_label])
    render_label = str(style.get("RenderMode") or "").strip()
    if render_label in _RENDER_MODE:
        put("synthesize.render_mode", _RENDER_MODE[render_label])
    # GUI 的「使用字幕样式」(UseSubtitleStyle) 关闭时 TaskFactory 传 ass_style="" / rounded_style=None，
    # 忽略所选样式名与圆角样式卡片（核心用内置默认）。只有开启时才把样式映射给 CLI。
    use_style = _safe_bool(video.get("UseSubtitleStyle", True), default=True)
    if "UseSubtitleStyle" in video:
        put("synthesize.use_style", use_style)
    if use_style and str(style.get("StyleName") or "").strip():
        put("synthesize.style", str(style["StyleName"]).strip())

    rounded = _section(gui, "RoundedBgStyle")
    if rounded and render_label == "圆角背景" and use_style:
        mapping = {
            "FontName": ("font_name", str),
            "FontSize": ("font_size", int),
            "TextColor": ("text_color", str),
            "BgColor": ("bg_color", str),
            "CornerRadius": ("corner_radius", int),
            "PaddingH": ("padding_h", int),
            "PaddingV": ("padding_v", int),
            "MarginBottom": ("margin_bottom", int),
            "LineSpacing": ("line_spacing", int),
            "LetterSpacing": ("letter_spacing", int),
        }
        override = {}
        for gui_key, (cli_key, cast) in mapping.items():
            if gui_key in rounded and rounded[gui_key] is not None:
                try:
                    override[cli_key] = cast(rounded[gui_key])
                except (TypeError, ValueError):
                    pass
        if override:
            # CLI synthesize 读取的 synthesize.style_override 是 JSON 字符串（见 commands/synthesize.py）
            put("synthesize.style_override", json.dumps(override, ensure_ascii=False))

    return out
