"""r16：自动批量处理 —— 「未处理视频」扫描规则（可配置层级 + 可配置后缀）。

规则与用户需求一一对应：
* **后缀**：只读取后缀在「可识别后缀集合」里的文件。默认集合 =
  ``SupportedVideoFormats`` 的视频后缀（mp4/mkv/ts/m2ts/mov/avi/flv/wmv/webm…）∪ 平台常见的音频后缀
  （wav/mp3/flac/m4a/aac/ogg/opus/wma/aiff/ape/…）+ 保守补充的常见视频容器（m2v/3gp/3g2/divx/…）。
  用户可以删掉其中任意一项（例如删掉 mp4 → 扫描文件夹时 mp4 不再进入自动批量处理页），
  也可以手动添加新后缀（自动规范化：小写、去掉前导 ``.``/``*``、去空白、去重）。空集合 = 什么都不读。
* **层级**：选择文件夹后可以设置往下读几层嵌套子文件夹：``0`` = 无限层（默认），
  ``N>0`` = 只往下读 N 层（根目录里的文件 + 最深 N 层子目录里的文件）。
  不进入隐藏目录，不跟随 junction / 符号链接目录，避免兜圈。
* 文件名以 ``【旧日】`` 开头的一律跳过 —— 那是本软件合成出来的成片，不是待处理素材；
* 已登记在「已处理视频记录表」里的文件跳过（按规范化路径比较，Windows 不区分大小写）；
* 结果顺序稳定（当前目录文件在前，子目录按名称递归）。

r16 起旧的 ``MAX_SCAN_DEPTH`` 已不存在：默认无限层；为了兼容仍接受 ``max_depth`` 关键字
（``0`` 或 ``None`` 表示无限层）。
"""

from __future__ import annotations

import os
from typing import Iterable, List, Optional, Sequence, Set, Union

from videocaptioner.core.entities import SupportedAudioFormats, SupportedVideoFormats
from videocaptioner.core.utils.processed_ledger import normalize_key

OLD_DAY_PREFIX = "【旧日】"
DEFAULT_SCAN_DEPTH = 0  # 0 = 无限层
DEPTH_INFINITE = 0
MAX_DEPTH_LIMIT = 99

# 内置可识别后缀（默认全部启用）：软件支持的视频 + 音频 + 常见视频容器补充
EXTRA_MEDIA_EXTENSIONS = (
    "m2v",  # MPEG-2 video elementary stream
    "mpv",
    "3gp",
    "3g2",
    "divx",
    "xvid",
    "mod",
    "tod",
    "trp",
    "m2t",
    "m2ts",
    "vro",
    "dat",
)
DEFAULT_VIDEO_EXTENSIONS = tuple(fmt.value.lower() for fmt in SupportedVideoFormats) + tuple(
    e for e in EXTRA_MEDIA_EXTENSIONS if e.lower() not in {f.value.lower() for f in SupportedVideoFormats}
)
DEFAULT_AUDIO_EXTENSIONS = tuple(fmt.value.lower() for fmt in SupportedAudioFormats)

# 自动批量处理默认识别的后缀 = 视频 + 音频（"MP4、WAV、TS 等常规视频后缀都加入"）
DEFAULT_MEDIA_EXTENSIONS: List[str] = sorted(
    {e.lower() for e in list(DEFAULT_VIDEO_EXTENSIONS) + list(DEFAULT_AUDIO_EXTENSIONS)}
)
# 向后兼容的名字
VIDEO_EXTENSIONS = {f".{fmt.value.lower()}" for fmt in SupportedVideoFormats}
MAX_SCAN_DEPTH = None  # r16：默认无限层（保留名字供旧引用；0/None 都表示无限）


def normalize_extension(ext: object) -> str:
    """把用户输入的后缀规范化为不带点的小写形式（如 ``.MP4`` → ``mp4``，``*.Ts`` → ``ts``）。"""
    s = str(ext or "").strip().lower()
    while s.startswith("*"):
        s = s[1:]
    while s.startswith("."):
        s = s[1:]
    return s.strip()


def normalize_extensions(values: Iterable[object]) -> List[str]:
    """规范化并去重（保留给定顺序）。"""
    out: List[str] = []
    seen: Set[str] = set()
    for v in values or ():
        e = normalize_extension(v)
        if not e or e in seen:
            continue
        seen.add(e)
        out.append(e)
    return out


def is_valid_extension(ext: str) -> bool:
    """后缀是否合法：非空、长度 ≤ 16，只允许 ASCII 字母/数字（以及 + - _）。"""
    e = normalize_extension(ext)
    if not e or len(e) > 16:
        return False
    return all((ch.isascii() and ch.isalnum()) or ch in "+-_" for ch in e)


def is_recognized_media(path: str, extensions: Optional[Iterable[str]] = None) -> bool:
    """文件后缀是否在可识别后缀集合中（``extensions=None`` 用默认集合）。"""
    allowed = set(DEFAULT_MEDIA_EXTENSIONS if extensions is None else normalize_extensions(extensions))
    ext = normalize_extension(os.path.splitext(str(path))[1])
    return bool(ext) and ext in allowed


def is_video_file(path: str, extensions: Optional[Iterable[str]] = None) -> bool:
    """r16：是否属于「自动批量处理」可识别的媒体文件（默认视频 + 音频；可传自定义后缀集合）。

    ``extensions`` 为空集合时什么都不匹配（用户把后缀全部删掉的情形）。
    """
    return is_recognized_media(path, extensions)


def has_old_day_prefix(path: str) -> bool:
    """文件名前面是否有【旧日】前缀（即已经是本软件输出/处理过的成片）。"""
    return os.path.basename(str(path)).startswith(OLD_DAY_PREFIX)


def expected_output_path(path: str) -> str:
    """按本软件命名规则，原视频处理后生成的成片路径（仅计算，不检查是否存在）。"""
    directory = os.path.dirname(os.path.abspath(path))
    stem = os.path.splitext(os.path.basename(path))[0]
    return os.path.join(directory, f"{OLD_DAY_PREFIX}{stem}.mp4")


def _is_reparse_dir(entry: os.DirEntry) -> bool:
    """目录是否为符号链接 / junction（不跟随）。"""
    try:
        if entry.is_symlink():
            return True
    except OSError:
        return True
    try:
        is_junction = getattr(os.path, "is_junction", None)
        if callable(is_junction) and is_junction(entry.path):
            return True
    except OSError:
        return True
    return False


def _normalize_depth(max_depth: Optional[int]) -> Optional[int]:
    """把层级参数规范化：None/0 → None（无限层）；正整数 → 该值（根目录下最深层数）。"""
    if max_depth is None:
        return None
    try:
        value = int(max_depth)
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    return value


def iter_media_files(
    folder: str,
    extensions: Optional[Sequence[str]] = None,
    max_depth: Optional[int] = DEFAULT_SCAN_DEPTH,
) -> List[str]:
    """递归列出文件夹内全部可识别媒体文件（按后缀/层级；未做记录表/前缀过滤）。

    * ``extensions=None``：使用默认（全部内置视频+音频后缀）；空序列：不匹配任何文件；
    * ``max_depth``：``None`` 或 ``0`` → 无限层；``N>0`` → 只往下读 N 层子目录
      （根目录里的文件总会被读取，N=1 表示根目录 + 第一层子目录，N=2 再多一层……）。
    """
    if not folder or not os.path.isdir(folder):
        return []
    allowed = set(DEFAULT_MEDIA_EXTENSIONS if extensions is None else normalize_extensions(extensions))
    if not allowed:
        return []
    depth_limit = _normalize_depth(max_depth)
    found: List[str] = []

    def _walk(directory: str, depth: int) -> None:
        try:
            with os.scandir(directory) as it:
                entries = list(it)
        except OSError:
            return
        files: List[str] = []
        subdirs: List[str] = []
        for entry in entries:
            name = entry.name
            if name.startswith("."):
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    if not _is_reparse_dir(entry):
                        subdirs.append(entry.path)
                elif entry.is_file(follow_symlinks=False):
                    ext = normalize_extension(os.path.splitext(name)[1])
                    if ext and ext in allowed:
                        files.append(entry.path)
            except OSError:
                continue
        for f in sorted(files, key=lambda p: os.path.basename(p).lower()):
            found.append(f)
        # depth = 当前目录相对根目录的层数；只进入 depth < depth_limit 的子目录
        if depth_limit is not None and depth >= depth_limit:
            return
        for d in sorted(subdirs, key=lambda p: os.path.basename(p).lower()):
            _walk(d, depth + 1)

    _walk(os.path.abspath(os.path.normpath(folder)), 0)
    return found


def iter_video_files(
    folder: str,
    max_depth: Optional[int] = DEFAULT_SCAN_DEPTH,
    extensions: Optional[Sequence[str]] = None,
) -> List[str]:
    """旧名字（r15 测试/调用方）：r16 起默认无限层、默认视频+音频后缀，可传自定义后缀。"""
    return iter_media_files(folder, extensions=extensions, max_depth=max_depth)


def find_unprocessed_videos(
    folder: str,
    processed_keys: Iterable[str] | Set[str],
    extensions: Optional[Sequence[str]] = None,
    max_depth: Optional[int] = DEFAULT_SCAN_DEPTH,
    ignored_keys: Optional[Iterable[str]] = None,
) -> List[str]:
    """返回该文件夹中「未处理」的媒体文件：在可识别后缀内、层级内、不在记录表、文件名无【旧日】前缀。

    r19：额外支持
    * ``ignored_keys`` —— 用户从任务表「删除所选」移出过的文件（规范化键），扫描不再自动加回；
      （用户清除记录后要求重新处理的文件由页面层根据记录表的 reprocess 标记决定不自动补登记。）
    """
    processed = set(processed_keys or ())
    ignored = set(ignored_keys or ())
    result: List[str] = []
    for path in iter_media_files(folder, extensions=extensions, max_depth=max_depth):
        if has_old_day_prefix(path):
            continue
        key = normalize_key(path)
        if key in processed:
            continue
        if key in ignored:
            continue
        result.append(os.path.abspath(os.path.normpath(path)))
    return result


def depth_label(max_depth: Optional[Union[int, str]]) -> str:
    """层级的人类可读描述（界面提示用）。"""
    d = _normalize_depth(max_depth)  # type: ignore[arg-type]
    if d is None:
        return "无限层（0）"
    return f"往下读 {d} 层子文件夹"
