"""数据模型与枚举（纯数据，无 Qt 依赖）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Optional


class Netdisk(Enum):
    BAIDU = "baidu"
    QUARK = "quark"

    @property
    def label(self) -> str:
        return "百度网盘" if self is Netdisk.BAIDU else "夸克网盘"


class ArchiveFormat(Enum):
    ZIP = "zip"
    SEVENZ = "7z"
    RAR = "rar"
    TAR = "tar"
    GZ = "gz"
    BZ2 = "bz2"
    XZ = "xz"


class ErrorKind(Enum):
    """可恢复/不可恢复错误分类，决定降级链下一步。"""

    AUTH = "auth"            # 缺少凭证或登录失效 → 提示去登录
    UNAVAILABLE = "unavailable"  # 分享失效/文件被删
    RATE_LIMITED = "rate_limited"  # 平台限流/风控
    TOOL_MISSING = "tool_missing"  # 本机缺工具（可换下一档实现）
    FAILED = "failed"        # 其他失败（可降级下一档）


class PipelineError(Exception):
    def __init__(self, message: str, kind: ErrorKind = ErrorKind.FAILED):
        super().__init__(message)
        self.message = message
        self.kind = kind


class PipelineStatus(Enum):
    WAITING = "等待中"
    DOWNLOADING = "下载中"
    EXTRACTING = "解压中"
    NEED_PASSWORD = "等待解压码"
    TRANSCRIBING = "生成字幕后处理中"
    ENCODING = "转码中"
    COMPLETED = "已完成"
    FAILED = "失败"
    CANCELLED = "已取消"

    def __str__(self) -> str:
        return self.value


@dataclass
class ArchiveInfo:
    """解压任务结果。"""

    extracted_dir: str = ""
    extracted_files: list[str] = field(default_factory=list)
    renamed_from: str = ""  # 假后缀原文件（如 xxx.mp4 → xxx.zip）
    renamed_to: str = ""
    layers: int = 0  # 实际解压层数（含嵌套）
    archives_seen: int = 0


@dataclass
class MediaFile:
    path: str
    duration: float = 0.0
    video_codec: str = ""
    width: int = 0
    height: int = 0
    has_audio: bool = False


@dataclass
class SubtitleOutcome:
    srt_path: str = ""
    ass_path: str = ""
    segments: int = 0
    used_llm: bool = False


@dataclass
class VideoEncodeResult:
    output_path: str = ""
    encoder: str = ""  # av1_nvenc / libsvtav1
    skipped: bool = False  # 源本身已是 AV1
    elapsed: float = 0.0


@dataclass
class StageResult:
    ok: bool
    message: str = ""
    data: Optional[object] = None


@dataclass
class PipelineSettings:
    """一次「开始」时的全部选项（从 UI 控件读出，纯数据）。"""

    download_dir: str = ""
    download_method: str = "auto"  # auto | official | third_party | official_gui
    model_for_encode: str = "auto"  # 留作扩展
    # 字幕
    asr: str = "bijie"  # 预留：bijian / faster-whisper / whisper-api ...
    subtitle_enable: bool = True
    subtitle_need_llm: bool = False
    subtitle_optimize: bool = False
    subtitle_translate: bool = False
    subtitle_style: str = "default"
    subtitle_layout: str = "原文在上"
    subtitle_language: str = "自动检测"
    # AV1
    av1_cq: int = 36
    av1_preset: str = "p7"
    av1_tune: str = "hq"
    svtav1_crf: int = 32
    svtav1_preset: int = 6
    output_container: str = "mkv"
    keep_av1_in_subdir: bool = True
    skip_if_av1: bool = True
    # 杂项
    open_extract_dir: bool = True
    open_result_file: bool = False
    delete_after_success: bool = False

    @staticmethod
    def default() -> "PipelineSettings":
        return PipelineSettings()

    def normalized_dir(self) -> Path:
        p = Path(self.download_dir).expanduser()
        return p


def sanitize_dir_name(name: str, fallback: str = "media") -> str:
    """把链接标题/输出名清洗成可用于目录名的字符串。"""
    name = (name or "").strip()
    bad = r'<>:"/\|?*'
    name = "".join("_" if ch in bad else ch for ch in name).strip(" .")
    name = name[:80] or fallback
    return name
