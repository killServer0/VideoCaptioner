"""如何估算 Faster Whisper 在 CUDA 上的显存占用（供设置页「批量处理并发数」提示用）。

背景
----
设置页要按用户当前选的 Faster Whisper 模型动态显示「每个本地 Faster Whisper CUDA 任务约占用 XGB 显存」，
X 以 0.5GB 为步长向上取整。不同模型占用不同，这里集中维护一张「基准占用表」（单位 GB，float），
并提供一个把任意估算值按 0.5GB 向上取整的函数；改数值只需要改这里的表。

基准占用怎么来的（2026-12-25 本机实测：RTX 3060 Laptop 6GB，faster-whisper-xxl r245.2，CUDA，默认
compute_type（与软件在非 Blackwell 显卡上实际运行时一致），VAD silero_v4，faster-whisper-xxl 自带
8 秒英文语音；采样 nvidia-smi memory.used 的峰值减去空载基线 128MiB）：

    模型               峰值增量        估算基准(GB)   按 0.5GB 向上取整后显示
    tiny               0.25 GiB         0.3            0.5GB
    base               0.34 GiB         0.4            0.5GB
    small              0.75 GiB         0.8            1GB
    medium             1.90 GiB         1.9            2GB
    large-v3-turbo     1.40 GiB         1.4            1.5GB
    large-v2           3.31 GiB*        2.9            3GB
    large-v3           3.28 GiB*        2.9            3GB

  * large 系对短音频（8~20 秒）实测约 2.25~2.3GiB；30 秒以上的音频峰值能到 3.2~3.3GiB
    （激活/上下文随解码窗口增长），所以按「约 3GB」提示——用户要求 large-v3 显示 3GB。
    这里把 large 系估算基准取 2.9GB（介于短音频与长音频的实测峰值之间），向上取整到 3GB。
  * 实际占用还会随显卡/驱动、compute_type（Blackwell 上强制 float16 会更吃一点）、是否开人声分离
    （--ff_mdx_kim2 会额外加载模型）、音频长度、同时开 VAD 与否略有浮动，提示语只用来帮用户选并发数，
    不是硬性保证。
"""

from __future__ import annotations

from typing import Dict, Optional

from videocaptioner.core.entities import FasterWhisperModelEnum

# ------------------------------------------------------------------ 参数
STEP_GB = 0.5  # 向上取整的步长（GB）

# 每个模型「单任务 CUDA 显存占用」估算基准（GB，未取整）；数值见模块文档的实测表
MODEL_VRAM_GB: Dict[str, float] = {
    "tiny": 0.3,
    "base": 0.4,
    "small": 0.8,
    "medium": 1.9,
    "large-v1": 2.9,
    "large-v2": 2.9,
    "large-v3": 2.9,
    "large-v3-turbo": 1.4,
    "turbo": 1.4,
}
DEFAULT_VRAM_GB = 2.9  # 未知模型名时的保守值（按 large 系列算）

_UNIT = "GB"


def normalize_model_name(model: object) -> str:
    """把模型设置值（FasterWhisperModelEnum / 字符串 / None）统一成小写短名。"""
    if model is None:
        return ""
    # OptionsConfigItem 的值是枚举（FasterWhisperModelEnum.TINY 等）
    value = getattr(model, "value", model)
    text = str(value).strip().lower()
    # 允许传入 "Systran/faster-whisper-large-v3" 这类路径式名称
    if "/" in text:
        text = text.rsplit("/", 1)[-1]
    text = text.replace("faster-whisper-", "").replace("faster_whisper_", "")
    return text


def vram_gb_for_model(model: object) -> float:
    """返回该模型单任务显存占用的估算基准（GB，未取整 float）。未知模型用 DEFAULT_VRAM_GB。"""
    name = normalize_model_name(model)
    if name in MODEL_VRAM_GB:
        return MODEL_VRAM_GB[name]
    alt = name.replace("_", "-")
    if alt in MODEL_VRAM_GB:
        return MODEL_VRAM_GB[alt]
    return DEFAULT_VRAM_GB


def ceil_to_half_gb(value_gb: float) -> float:
    """把数值按 0.5GB 为步长向上取整：2.6→3.0，2.4→2.5，1.9→2.0，1.0→1.0，0→0。负数按 0 处理。"""
    try:
        v = float(value_gb)
    except (TypeError, ValueError):
        return 0.0
    if v <= 0:
        return 0.0
    # 先抹掉极小的浮点误差（例如 2.0000000001 不该被进位到 2.5），再向上取整到 STEP_GB 的整数倍
    v = round(v, 6)
    return -(-v // STEP_GB) * STEP_GB


def format_gb(value_gb: float) -> str:
    """格式化 GB 数字：整数值省略小数（3GB、2GB），半值保留一位（2.5GB、1.5GB）。"""
    v = ceil_to_half_gb(value_gb)
    if abs(v - round(v)) < 1e-9:
        return f"{int(round(v))}{_UNIT}"
    return f"{v:.1f}{_UNIT}"


def display_vram_for_model(model: object) -> str:
    """该模型在提示语里显示的显存占用文本，例如 '3GB' / '1.5GB' / '2GB'。"""
    return format_gb(vram_gb_for_model(model))


def batch_concurrency_hint(model: Optional[object] = None) -> str:
    """设置页「批量处理并发数」卡片下方提示语（r9 起按当前 Faster Whisper 模型动态生成）。

    文案（large-v3 时）::

        批量处理页同时运行的任务数，每个本地Faster Whisper CUDA任务约占用3GB显存(large-v3)

    {占用} 按当前所选模型估算并按 0.5GB 向上取整，括号里的模型名也随所选模型变化。
    没有显式传入 model 时读当前配置 cfg.faster_whisper_model。
    """
    name = normalize_model_name(model)
    if not name:
        try:
            from videocaptioner.ui.common.config import cfg

            name = normalize_model_name(cfg.faster_whisper_model.value)
        except Exception:  # noqa: BLE001
            name = FasterWhisperModelEnum.LARGE_V3.value
    if not name:
        name = FasterWhisperModelEnum.LARGE_V3.value
    vram = display_vram_for_model(name)
    return f"批量处理页同时运行的任务数，每个本地Faster Whisper CUDA任务约占用{vram}显存({name})"
