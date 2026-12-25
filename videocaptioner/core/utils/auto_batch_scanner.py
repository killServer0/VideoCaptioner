"""r15：自动批量处理 —— 「未处理视频」扫描规则。

规则（与产品需求一一对应）：
* 只读取视频文件（``SupportedVideoFormats``，不含音频/字幕/其它文件）；
* 递归读取指定文件夹（含子文件夹，深度上限 ``MAX_SCAN_DEPTH``；不进入隐藏目录，不跟随即
  junction / 符号链接目录，避免兜圈）；
* 文件名以 ``【旧日】`` 开头的一律跳过 —— 那是本软件合成出来的成片，不是待处理素材；
* 已登记在「已处理视频记录表」里的文件跳过（按规范化路径比较，Windows 不区分大小写）；
* 结果按（所在文件夹顺序、相对路径）稳定排序，便于界面展示与测试。
"""

from __future__ import annotations

import os
from typing import Iterable, List, Set

from videocaptioner.core.entities import SupportedVideoFormats
from videocaptioner.core.utils.processed_ledger import normalize_key

OLD_DAY_PREFIX = "【旧日】"
MAX_SCAN_DEPTH = 6
# 与记录表/合成输出保持一致：成片名 = 【旧日】<原视频去扩展名>.mp4
VIDEO_EXTENSIONS = {f".{fmt.value.lower()}" for fmt in SupportedVideoFormats}


def is_video_file(path: str) -> bool:
    """是否为本软件支持的视频格式（只看扩展名）。"""
    return os.path.splitext(str(path))[1].lower() in VIDEO_EXTENSIONS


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
        is_junction = getattr(os.path, "isjunction", None)
        if callable(is_junction) and is_junction(entry.path):
            return True
    except OSError:
        return True
    return False


def iter_video_files(folder: str, max_depth: int = MAX_SCAN_DEPTH) -> List[str]:
    """os.walk 风格递归列出文件夹内全部视频文件（未做任何过滤，只按扩展名/深度/隐藏目录）。"""
    if not folder or not os.path.isdir(folder):
        return []
    found: List[str] = []
    root_depth = len(os.path.normpath(folder).rstrip("\\/").split(os.sep))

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
                    if is_video_file(name):
                        files.append(entry.path)
            except OSError:
                continue
        for f in sorted(files, key=lambda p: os.path.basename(p).lower()):
            found.append(f)
        if depth >= max_depth:
            return
        for d in sorted(subdirs, key=lambda p: os.path.basename(p).lower()):
            _walk(d, depth + 1)

    _walk(os.path.abspath(os.path.normpath(folder)), 0)
    # root_depth 仅用于调试/可读性；深度从当前文件夹开始按层级计算
    _ = root_depth
    return found


def find_unprocessed_videos(folder: str, processed_keys: Iterable[str] | Set[str]) -> List[str]:
    """返回该文件夹中「未处理」的视频：不在记录表、文件名无【旧日】前缀。"""
    processed = set(processed_keys or ())
    result: List[str] = []
    for path in iter_video_files(folder):
        if has_old_day_prefix(path):
            continue
        if normalize_key(path) in processed:
            continue
        result.append(os.path.abspath(os.path.normpath(path)))
    return result
