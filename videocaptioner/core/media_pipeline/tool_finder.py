"""定位外部工具：ffmpeg / ffprobe / 7z / bdpan / BaiduPCS-Go 等。

查找顺序：环境变量（VIDEOCAPTIONER_<TOOL>_PATH，用户明确指定要用的那一个）→ PATH → 常见安装目录。
环境变量必须优先于 PATH：否则机器上 PATH 里那份和用户想用的那份不一致时，设置项会被静默忽略。
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Iterable, Optional


def _windows_candidates(name: str) -> Iterable[Path]:
    if os.name != "nt":
        return []
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    local = os.environ.get("LOCALAPPDATA", "")
    return [
        Path(pf) / "7-Zip" / "7z.exe",
        Path(pf86) / "7-Zip" / "7z.exe",
        Path(r"D:\7-Zip") / "7z.exe",
        Path(local) / "Programs" / "NanaZip" / "NanaZip.exe" if local else Path(pf) / "NanaZip" / "NanaZip.exe",
    ]


def _find(exe_names: list[str], env_var: str, extra_candidates: Iterable[Path] = (), *, use_7zip_candidates: bool = False) -> Optional[str]:
    # 1) 环境变量显式指定（存在才用；文件名写错时退回自动查找，避免整个工具“消失”）
    env = os.environ.get(env_var, "").strip().strip('"')
    if env and Path(env).is_file():
        return env
    # 2) PATH
    for name in exe_names:
        p = shutil.which(name)
        if p:
            return p
    # 3) 常见安装目录
    candidates = list(extra_candidates)
    if use_7zip_candidates:
        candidates += list(_windows_candidates(exe_names[0]))
    for cand in candidates:
        if cand and cand.is_file():
            return str(cand)
    return None


def find_ffmpeg() -> Optional[str]:
    return _find(["ffmpeg", "ffmpeg.exe"], "VIDEOCAPTIONER_FFMPEG_PATH")


def find_ffprobe() -> Optional[str]:
    # 优先与 ffmpeg 同目录
    ff = find_ffmpeg()
    if ff:
        sib = Path(ff).with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
        if sib.is_file():
            return str(sib)
    return _find(["ffprobe", "ffprobe.exe"], "VIDEOCAPTIONER_FFPROBE_PATH")


def find_7z() -> Optional[str]:
    return _find(["7z", "7zz", "7za", "7z.exe", "7zz.exe"], "VIDEOCAPTIONER_7Z_PATH", use_7zip_candidates=True)


def find_bdpan() -> Optional[str]:
    extra = []
    home = Path.home()
    extra += [
        home / ".local" / "bin" / ("bdpan.exe" if os.name == "nt" else "bdpan"),
        Path(os.environ.get("LOCALAPPDATA", "")) / "bdpan" / "bdpan.exe" if os.environ.get("LOCALAPPDATA") else home / "bdpan.exe",
    ]
    return _find(["bdpan", "bdpan.exe"], "VIDEOCAPTIONER_BDPAN_PATH", extra)


def find_baidupcs_go() -> Optional[str]:
    extra = [Path.home() / "BaiduPCS-Go" / "BaiduPCS-Go.exe"]
    return _find(["BaiduPCS-Go", "BaiduPCS-Go.exe"], "VIDEOCAPTIONER_BAIDUPCS_PATH", extra)


def tool_report() -> dict[str, Optional[str]]:
    """给 UI 展示的依赖清单。"""
    return {
        "ffmpeg": find_ffmpeg(),
        "ffprobe": find_ffprobe(),
        "7z": find_7z(),
        "bdpan": find_bdpan(),
        "BaiduPCS-Go": find_baidupcs_go(),
    }


def sha256_file(path: Path, chunk: int = 1024 * 1024) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            data = fh.read(chunk)
            if not data:
                break
            h.update(data)
    return h.hexdigest()


def is_windows() -> bool:
    return sys.platform.startswith("win")
