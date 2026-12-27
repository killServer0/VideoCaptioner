"""压缩包处理：魔数识别（假后缀）、加密检测、解压、分卷/嵌套递归解压。

依赖外部 7-Zip（``7z.exe``），因为它是唯一能在 Windows 上「zip + 7z + rar + 多
种 dmg/tar」都用同一套命令行处理、并且跨版本稳定的工具（本机 26.02 实测）。

实测（7-Zip 26.02，见 docs/decisions-media-pipeline.md）：
* 加密 zip（仅数据加密）：``7z l -slt`` 不含口令也能列出条目，条目里有 ``Encrypted = +``；
* 加密 7z（``-mhe=on`` 头部加密）：``7z l -slt`` 直接报 ``Cannot open encrypted archive. Wrong password?``；
* 口令错误：``ERROR: Wrong password``（zip）/ ``Cannot open encrypted archive``（7z）。
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional

from .models import ArchiveFormat, ArchiveInfo, ErrorKind, PipelineError
from .tool_finder import find_7z

logger_prefix = "[archive]"

# 魔数 → 格式（覆盖常见压缩包；故意不包含 mp4 等媒体格式）
_MAGIC = [
    (b"PK\x03\x04", ArchiveFormat.ZIP),
    (b"PK\x05\x06", ArchiveFormat.ZIP),  # 空 zip
    (b"PK\x07\x08", ArchiveFormat.ZIP),  # 分卷 zip
    (b"7z\xbc\xaf\x27\x1c", ArchiveFormat.SEVENZ),
    (b"Rar!\x1a\x07\x00", ArchiveFormat.RAR),
    (b"Rar!\x1a\x07\x01\x00", ArchiveFormat.RAR),  # rar5
    (b"\x1f\x8b", ArchiveFormat.GZ),
    (b"BZh", ArchiveFormat.BZ2),
    (b"\xfd7zXZ\x00", ArchiveFormat.XZ),
]
_TAR_MAGIC_OFFSET = 257  # "ustar"

# 常见媒体后缀（判断「假后缀」时给个提示，不改变处理逻辑）
VIDEO_EXT = {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".ts", ".m2ts", ".mts", ".webm", ".mpg", ".mpeg", ".rmvb", ".vob", ".f4v", ".3gp"}
AUDIO_EXT = {".mp3", ".flac", ".wav", ".aac", ".m4a", ".ogg", ".opus", ".wma", ".ape"}
SUBTITLE_EXT = {".srt", ".ass", ".vtt", ".ssa"}
ARCHIVE_EXT = {
    ".zip": ArchiveFormat.ZIP,
    ".7z": ArchiveFormat.SEVENZ,
    ".rar": ArchiveFormat.RAR,
    ".tar": ArchiveFormat.TAR,
    ".gz": ArchiveFormat.GZ,
    ".tgz": ArchiveFormat.GZ,
    ".bz2": ArchiveFormat.BZ2,
    ".xz": ArchiveFormat.XZ,
}

MAX_NESTED_DEPTH = 3


@dataclass
class ProbeResult:
    fmt: Optional[ArchiveFormat]
    encrypted: bool
    header_encrypted: bool = False
    entries: int = 0
    raw: str = ""


def _read_head(path: Path, n: int = 512) -> bytes:
    try:
        with open(path, "rb") as fh:
            return fh.read(n)
    except OSError:
        return b""


def detect_format(path: Path) -> Optional[ArchiveFormat]:
    """按文件头魔数识别真实压缩格式；不是压缩包返回 None。"""
    head = _read_head(path, 600)
    if not head:
        return None
    for magic, fmt in _MAGIC:
        if head.startswith(magic):
            return fmt
    if len(head) > _TAR_MAGIC_OFFSET + 5 and head[_TAR_MAGIC_OFFSET: _TAR_MAGIC_OFFSET + 5] == b"ustar":
        return ArchiveFormat.TAR
    return None


def looks_like_archive(path: Path) -> bool:
    """后缀是已知的压缩包扩展 **或** 魔数命中（假后缀也返回 True）。"""
    if path.suffix.lower() in ARCHIVE_EXT:
        return True
    return detect_format(path) is not None


def is_volume_part(path: Path) -> bool:
    """分卷压缩包的「后续分卷」（不是第一个分卷）：.002/.003…（7z/zip 分卷）、.z02..、.r00、.part2.rar 等。

    第一个分卷（.001 / .z01 / .part1）返回 False —— 它才是要被解开的那一个。
    """
    name = path.name.lower()
    for suffix in (".002", ".003", ".004", ".005", ".006", ".007", ".008", ".009"):
        if name.endswith(suffix):
            return True
    if len(name) >= 4 and name[-4:-1] == ".z0" and name[-1].isdigit() and name[-1] != "1":
        return True
    if len(name) >= 4 and name[-4] == "r" and name[-3:].isdigit():
        return True
    if ".part" in name and name.split(".part")[-1].split(".")[0].isdigit():
        idx = name.split(".part")[-1].split(".")[0]
        return idx not in ("1", "01")
    return False


def is_volume_first(path: Path) -> bool:
    """多卷压缩包的第一卷（文件名必须保持原样，7z 靠文件名找 .002/.003 后续卷）。

    例：``a.7z.001`` / ``a.zip.001`` / ``a.zip.z01`` / ``a.part1.rar`` / ``a.part01.rar``。
    这些文件虽然魔数命中 zip/7z，但**不能**按「假后缀」改名（改了扩展名 7z 就找不到后续卷，报 CRC/意外结束/打不开）。
    """
    name = path.name.lower()
    if name.endswith(".001"):
        return True
    if len(name) >= 4 and name[-4:-1] == ".z0" and name[-1] == "1":
        return True
    if ".part" in name:
        tail = name.split(".part")[-1]
        idx = tail.split(".")[0]
        if idx.isdigit() and idx in ("1", "01"):
            return True
    return False


class ArchiveError(PipelineError):
    pass


def _run_7z(args: List[str], timeout: float = 3600) -> subprocess.CompletedProcess:
    exe = find_7z()
    if not exe:
        raise ArchiveError("未找到 7-Zip（请安装 7-Zip 或设置 VIDEOCAPTIONER_7Z_PATH）", ErrorKind.TOOL_MISSING)
    cmd = [exe] + args
    creation = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=creation, timeout=timeout)
    except subprocess.TimeoutExpired as exc:  # pragma: no cover - 极端情况
        raise ArchiveError(f"7-Zip 超时：{exc}") from exc


def probe(path: Path, password: str = "") -> ProbeResult:
    """探测压缩包是否加密/头部加密；不写盘。"""
    pwd_args = [f"-p{password}"] if password else ["-p"]
    proc = _run_7z(["l", "-slt"] + pwd_args + [str(path)])
    out = (proc.stdout or "") + (proc.stderr or "")
    header_enc = "Cannot open encrypted archive" in out or "Headers Error" in out
    encrypted = header_enc
    entries = 0
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("Path = "):
            entries += 1
        if line == "Encrypted = +":
            encrypted = True
    return ProbeResult(fmt=detect_format(path), encrypted=encrypted, header_encrypted=header_enc, entries=entries, raw=out)


def _prepare_target_for_fake_suffix(path: Path) -> Path:
    """假后缀：按魔数把扩展名改回真实格式。返回（可能改名后的）路径。"""
    if path.name.lower().endswith(".001") or is_volume_first(path) or is_volume_part(path):
        # 分卷（含第一卷）：文件名是 7z 拼装后续卷的索引，绝不改名
        return path
    fmt = detect_format(path)
    if fmt is None:
        return path
    want = next((ext for ext, f in ARCHIVE_EXT.items() if f is fmt and ext in (".zip", ".7z", ".rar", ".tar", ".gz", ".bz2", ".xz")), None)
    if want and path.suffix.lower() != want:
        target = path.with_suffix(want)
        if not target.exists():
            path.rename(target)
            return target
    return path


def _collect_archives(files: List[Path]) -> List[Path]:
    """从解压产物里挑出还需要继续解的压缩包（跳过后续分卷）。"""
    out = []
    for f in files:
        if not f.is_file():
            continue
        if not looks_like_archive(f):
            continue
        if is_volume_part(f):
            continue
        out.append(f)
    return out


def _extract_one(path: Path, dest: Path, password: str) -> subprocess.CompletedProcess:
    args = ["x", "-y", f"-o{dest}"]
    if password:
        args.append(f"-p{password}")
    else:
        args.append("-p")
    args.append(str(path))
    return _run_7z(args)


def extract_recursive(
    archive_paths: List[Path],
    dest_dir: Path,
    password_for: Callable[[Path, bool], Optional[str]],
    max_depth: int = MAX_NESTED_DEPTH,
    max_password_retries: int = 2,
) -> ArchiveInfo:
    """解压（含分卷、嵌套、假后缀）。

    ``password_for(path, header_encrypted) -> str | None`` 由调用方提供（UI 弹窗）。
    加密包输错口令会再次询问，最多问 ``max_password_retries + 1`` 次；用户取消（``None``）
    或次数用尽时抛 ``ArchiveError``（kind=FAILED），由调用方把这条链接标失败并继续下一条。
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    info = ArchiveInfo(extracted_dir=str(dest_dir))
    queue: List[tuple[Path, int]] = []
    for p in archive_paths:
        fixed = _prepare_target_for_fake_suffix(p)
        if fixed != p:
            info.renamed_from, info.renamed_to = str(p), str(fixed)
        queue.append((fixed, 1))

    seen = set()
    while queue:
        current, depth = queue.pop(0)
        key = str(current.resolve())
        if key in seen:
            continue
        seen.add(key)
        if depth > max_depth:
            continue
        probe_res = probe(current)
        info.archives_seen += 1
        pwd = ""
        if probe_res.encrypted:
            provided = password_for(current, probe_res.header_encrypted)
            if provided is None:
                raise ArchiveError(f"未提供解压码：{current.name}", ErrorKind.FAILED)
            pwd = provided
        base_name = current.stem
        if is_volume_first(current):
            # a.7z.001 → a ；a.part1.rar → a
            base_name = current.name[: -len(".001")] if current.name.lower().endswith(".001") else current.stem
            if base_name.lower().endswith((".7z", ".zip", ".rar", ".tar", ".exe")):
                base_name = Path(base_name).stem
            if ".part" in base_name.lower():
                base_name = base_name.split(".part")[0]
        sub_dest = dest_dir / (base_name if depth > 1 else "extracted")
        n = 1
        while sub_dest.exists():
            n += 1
            sub_dest = dest_dir / (base_name + f"_{n}") if depth > 1 else dest_dir / f"extracted_{n}"
        attempts = 0
        while True:
            proc = _extract_one(current, sub_dest, pwd)
            out = (proc.stdout or "") + (proc.stderr or "")
            wrong = "Wrong password" in out or (
                proc.returncode != 0 and ("Cannot open encrypted archive" in out or "Headers Error" in out)
            )
            if proc.returncode == 0 and not wrong:
                break
            # 分卷缺失/不完整：7z 对「加密 zip 少后续卷」也会报 Wrong password?（带问号）——那不是口令错，
            # 直接给可操作的提示，别让用户反复输口令（实测：7z 26.02，加密 zip 分卷缺后续卷 → Unexpected end of archive）
            incomplete = any(
                k in out
                for k in (
                    "Unexpected end of archive",
                    "Cannot find",
                    "Missing volume",
                    "Cannot open the file as [",
                    "is not a Rar",
                    "Next volume is required",
                )
            )
            if incomplete:
                raise ArchiveError(
                    f"解压失败（分卷不完整或已损坏）：{current.name}；请确认已下载全部分卷（.001/.002…）后重试",
                    ErrorKind.FAILED,
                )
            # 口令错：还有重试次数就重新弹窗问一次（用户取消 → None → 失败）
            if wrong and attempts < max_password_retries:
                attempts += 1
                provided = password_for(current, probe_res.header_encrypted)
                if provided is None:
                    raise ArchiveError(f"未提供解压码：{current.name}", ErrorKind.FAILED)
                pwd = provided
                continue
            if wrong:
                raise ArchiveError(f"解压码错误（已尝试 {attempts + 1} 次）：{current.name}", ErrorKind.FAILED)
            raise ArchiveError(f"解压失败：{current.name}\n{(proc.stderr or '')[-500:]}", ErrorKind.FAILED)
        info.layers = max(info.layers, depth)
        produced = [p for p in sub_dest.rglob("*") if p.is_file()]
        info.extracted_files.extend(str(p) for p in produced)
        for nested in _collect_archives(produced):
            queue.append((nested, depth + 1))
    return info


def organize_downloads(raw_dir: Path, into: Path) -> List[Path]:
    """把下载目录里「刚下载的」顶层条目移动到 ``into``，返回移动后的顶层路径列表。"""
    moved: List[Path] = []
    into.mkdir(parents=True, exist_ok=True)
    for entry in raw_dir.iterdir():
        target = into / entry.name
        n = 1
        while target.exists():
            n += 1
            target = into / f"{entry.stem}_{n}{entry.suffix}"
        shutil.move(str(entry), str(target))
        moved.append(target)
    return moved
