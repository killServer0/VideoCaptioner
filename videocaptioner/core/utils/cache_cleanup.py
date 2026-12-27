"""缓存统计与安全清理（设置页「清除缓存」）。

扫描三类可丢弃残留（按文件所在盘符汇总）：

* **应用缓存**：``APPDATA_PATH/cache`` —— diskcache 的 ASR / LLM / 翻译 / TTS / 版本状态、
  下载缓存、ASS 预览图等；
* **更新包缓存**：``APPDATA_PATH/updates`` —— 已经安装过的旧 Setup / zip，以及失败留下的 ``.part``；
* **临时残留**：系统 ``%TEMP%`` 里本软件命名的临时文件/目录（更新脚本与日志、
  ``rounded_subtitle_*``、``VideoCaptioner_subtitle_*``、``vc_mp_*.wav``、``temp_subtitle.ass``）。

**不清理**：工作文件夹（可能含成片、下载的视频与字幕）、模型、设置、日志、
网盘流水线产物与已处理记录 —— 这些不是缓存，删了会丢用户数据。

安全规则（用户要求「不要清理仍在被使用或写入的缓存」）：

* 清理只把目标**移入 Windows 回收站**（``FOF_ALLOWUNDO``），绝不永久删除；
* 移动前逐项复查：被任何进程占用（共享冲突）→ 跳过；最近仍写入 → 跳过；
  被运行中进程命令行引用 → 跳过；更新下载/安装中 → 整类跳过；
* 有处理任务运行时 → 应用缓存整类跳过（UI 传入 busy_reasons）；即使漏判，
  关闭缓存句柄后仍会用「文件是否仍被占用」再兜一层；
* 只对固定磁盘（回收站可用）执行；网络盘/可移动介质 → 跳过并报告，绝不降级成永久删除。
"""

from __future__ import annotations

import ctypes
import os
import re
import tempfile
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

KIND_APP_CACHE = "app_cache"
KIND_UPDATES = "update_cache"
KIND_TEMP = "temp_residue"

KIND_LABELS = {
    KIND_APP_CACHE: "应用缓存",
    KIND_UPDATES: "更新包缓存",
    KIND_TEMP: "临时残留",
}

# 这几个子目录是 diskcache（SQLite）：程序自己会一直持有连接，扫描时不能当成「被别的进程占用」；
# 清理前会先通过 cache_hooks 关闭连接，再复查真实占用。
DISKCACHE_DIRS = {"llm_translation", "asr_results", "tts_audio", "translate_results", "version_state"}

# 最近 N 秒内仍在写入 → 不清理（给正在写文件的进程留出缓冲）
RECENT_WRITE_GRACE_S = 120.0
UPDATE_RECENT_GRACE_S = 300.0
TEMP_RECENT_GRACE_S = 120.0

TEMP_DIR_PREFIXES = ("rounded_subtitle_",)
TEMP_FILE_PATTERNS = (
    re.compile(r"^VideoCaptioner_update_.+\.(?:bat|log|ps1)$", re.IGNORECASE),
    re.compile(r"^VideoCaptioner_install_update_.+\.ps1$", re.IGNORECASE),
    re.compile(r"^VideoCaptioner_subtitle_.+$", re.IGNORECASE),
    re.compile(r"^vc_mp_.+\.wav$", re.IGNORECASE),
    re.compile(r"^temp_subtitle\.ass$", re.IGNORECASE),
)

FILE_ATTRIBUTE_REPARSE_POINT = 0x400


# --------------------------------------------------------------------------- 数据模型
@dataclass(frozen=True)
class CacheItem:
    path: str
    kind: str
    label: str
    size: int
    files: int
    mtime: float = 0.0
    skip_reason: str = ""

    @property
    def drive(self) -> str:
        return drive_of(self.path)

    @property
    def clearable(self) -> bool:
        return not self.skip_reason

    @property
    def kind_label(self) -> str:
        return KIND_LABELS.get(self.kind, self.kind)


@dataclass
class KindSummary:
    kind: str
    total_bytes: int = 0
    clearable_bytes: int = 0
    protected_bytes: int = 0
    items: int = 0
    clearable_items: int = 0
    protected_items: int = 0


@dataclass
class DriveSummary:
    drive: str
    total_bytes: int = 0
    clearable_bytes: int = 0
    protected_bytes: int = 0
    items: int = 0
    clearable_items: int = 0
    protected_items: int = 0
    kinds: Dict[str, KindSummary] = field(default_factory=dict)


@dataclass
class CacheReport:
    items: List[CacheItem] = field(default_factory=list)
    scanned_at: float = 0.0
    busy_reasons: List[str] = field(default_factory=list)
    update_in_progress: bool = False

    @property
    def total_bytes(self) -> int:
        return sum(i.size for i in self.items)

    @property
    def clearable_bytes(self) -> int:
        return sum(i.size for i in self.items if i.clearable)

    @property
    def protected_bytes(self) -> int:
        return sum(i.size for i in self.items if not i.clearable)

    @property
    def total_files(self) -> int:
        return sum(i.files for i in self.items)

    def clearable_items(self) -> List[CacheItem]:
        return [i for i in self.items if i.clearable]

    def protected_items(self) -> List[CacheItem]:
        return [i for i in self.items if not i.clearable]

    def drive_summaries(self) -> Dict[str, DriveSummary]:
        out: Dict[str, DriveSummary] = {}
        for item in self.items:
            drive = item.drive
            summary = out.setdefault(drive, DriveSummary(drive))
            kind = summary.kinds.setdefault(item.kind, KindSummary(item.kind))
            summary.total_bytes += item.size
            summary.items += 1
            kind.total_bytes += item.size
            kind.items += 1
            if item.clearable:
                summary.clearable_bytes += item.size
                summary.clearable_items += 1
                kind.clearable_bytes += item.size
                kind.clearable_items += 1
            else:
                summary.protected_bytes += item.size
                summary.protected_items += 1
                kind.protected_bytes += item.size
                kind.protected_items += 1
        return dict(sorted(out.items(), key=lambda kv: kv[0]))


@dataclass
class CacheClearResult:
    removed: List[CacheItem] = field(default_factory=list)
    skipped: List[CacheItem] = field(default_factory=list)
    failed: List[CacheItem] = field(default_factory=list)
    moved_bytes: int = 0

    @property
    def skipped_count(self) -> int:
        return len(self.skipped) + len(self.failed)

    @property
    def all_skipped_items(self) -> List[CacheItem]:
        return list(self.skipped) + list(self.failed)


# --------------------------------------------------------------------------- 工具
def format_size(num: int) -> str:
    """人类可读大小（1024 进制，保留 2 位小数，去掉多余的 0）。"""
    n = float(max(0, int(num)))
    units = ("B", "KB", "MB", "GB", "TB")
    idx = 0
    while n >= 1024 and idx < len(units) - 1:
        n /= 1024.0
        idx += 1
    if idx == 0:
        return f"{int(n)} B"
    text = f"{n:.2f}".rstrip("0").rstrip(".")
    return f"{text} {units[idx]}"


def drive_of(path: os.PathLike | str) -> str:
    """盘符（``C:``）/ UNC 共享（``\\\\server\\share``），用于按盘汇总。"""
    text = str(path)
    drive = os.path.splitdrive(text)[0]
    if drive:
        if len(drive) == 2 and drive[1] == ":":
            return drive.upper()
        return drive
    return "/" if os.name != "nt" else "?"


def _default_appdata() -> Path:
    import videocaptioner.config as vc_config

    return Path(vc_config.APPDATA_PATH)


def _is_reparse(path: Path) -> bool:
    """符号链接 / junction / 其它 reparse point：不跟进、不清理。"""
    try:
        if path.is_symlink():
            return True
        if hasattr(os.path, "isjunction") and os.path.isjunction(path):  # type: ignore[attr-defined]
            return True
        st = path.lstat()
        return bool(getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT)
    except OSError:
        return False


def _tree_stats(path: Path) -> Tuple[int, int, float, bool]:
    """(总大小, 文件数, 最新修改时间, 是否完整扫描)。不跟进 reparse point。"""
    total = 0
    files = 0
    latest = 0.0
    complete = True
    try:
        st = path.lstat()
        latest = max(latest, st.st_mtime)
    except OSError:
        return 0, 0, 0.0, False
    if path.is_file():
        return st.st_size, 1, st.st_mtime, True
    try:
        for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
            try:
                latest = max(latest, os.stat(dirpath).st_mtime)
            except OSError:
                complete = False
            dirnames[:] = [d for d in dirnames if not _is_reparse(Path(dirpath) / d)]
            for name in filenames:
                fp = Path(dirpath) / name
                try:
                    fst = fp.lstat()
                except OSError:
                    complete = False
                    continue
                total += fst.st_size
                files += 1
                latest = max(latest, fst.st_mtime)
    except OSError:
        complete = False
    return total, files, latest, complete


def _mtime_recent(mtime: float, now: float, grace: float) -> bool:
    return bool(mtime) and (now - mtime) < grace


def _reason_recent(grace: float) -> str:
    if grace >= 60:
        return f"最近 {int(round(grace / 60))} 分钟内仍在写入"
    return f"最近 {int(grace)} 秒内仍在写入"


def _effective_mtime(path: Path, *, app_cache: bool = False) -> float:
    """缓存目录里「真实的最后写入时间」。

    SQLite（diskcache）在关闭连接时会把 WAL 合并进 cache.db，从而把 cache.db 的 mtime 刷新为“现在”；
    那只是记账动作，不是用户数据被写入。程序自己在 clean 前调用 ``close_all_caches()`` 时记录了
    关闭前每个文件的 mtime，这里取记录值与当前值里较旧的那个（只有 close 记账会刷新 mtime）。
    另外两个 SQLite 伴随文件不算数据写入：``-shm`` 是共享内存索引；``-wal`` 只有非空时才代表有
    尚未合并的写入（空 WAL 是刚打开数据库时建的，mtime 没有意义）。
    其它文件不受影响。
    """
    try:
        st = path.stat()
    except OSError:
        return 0.0
    if not app_cache:
        return st.st_mtime
    name = path.name.lower()
    if name.endswith("-shm"):
        return 0.0
    if name.endswith("-wal") and st.st_size == 0:
        return 0.0
    m = st.st_mtime
    try:
        from . import cache as _cache_mod

        # 同一文件的路径写法可能不同（Windows 大小写/分隔符/正斜杠），按规范化路径比对
        lookup = {os.path.normcase(os.path.abspath(str(k))): v for k, v in _cache_mod._MTIME_BEFORE_CLOSE.items()}
        before = lookup.get(os.path.normcase(os.path.abspath(str(path))), 0.0)
    except Exception:  # noqa: BLE001
        before = 0.0
    if before:
        m = min(m, before)
    return m


# --------------------------------------------------------------------------- 占用检测
_win_kernel32 = None


def _kernel32():
    global _win_kernel32
    if _win_kernel32 is None:
        if os.name != "nt":
            return None
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        k32.CreateFileW.restype = ctypes.c_void_p
        k32.CreateFileW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
        ]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle.restype = ctypes.c_int
        _win_kernel32 = k32
    return _win_kernel32


def _open_probe(path: Path, *, directory: bool = False) -> bool:
    """尝试以「不共享」方式打开；打不开（共享冲突/拒绝访问）视为正在使用。"""
    k32 = _kernel32()
    if k32 is None:
        return False
    GENERIC_READ = 0x80000000
    OPEN_EXISTING = 3
    FILE_ATTRIBUTE_NORMAL = 0x80
    FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    invalid = ctypes.c_void_p(-1).value
    flags = FILE_FLAG_BACKUP_SEMANTICS if directory else FILE_ATTRIBUTE_NORMAL
    handle = k32.CreateFileW(
        str(path), 0 if directory else GENERIC_READ, 0, None, OPEN_EXISTING, flags, None
    )
    if not handle or handle == invalid:
        err = ctypes.get_last_error()
        return err in (5, 32, 33)  # ERROR_ACCESS_DENIED / SHARING_VIOLATION / LOCK_VIOLATION
    k32.CloseHandle(handle)
    return False


def path_in_use(path: Path) -> bool:
    """文件/目录是否正被使用（目录会递归检查里面的文件）。"""
    try:
        if not path.exists():
            return False
    except OSError:
        return True
    if path.is_dir():
        if _open_probe(path, directory=True):
            return True
        try:
            for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
                for name in filenames:
                    if _open_probe(Path(dirpath) / name):
                        return True
        except OSError:
            return True
        return False
    return _open_probe(path)


def _collect_process_references(referenced_paths: Optional[Iterable[os.PathLike | str]] = None) -> List[str]:
    """正在运行进程的命令行/exe 字符串（小写），用于判断临时脚本/更新包是否正被引用。"""
    if referenced_paths is not None:
        return [str(Path(p)).lower() for p in referenced_paths]
    refs: List[str] = []
    try:
        import psutil

        for proc in psutil.process_iter(["exe", "cmdline"]):
            try:
                info = proc.info
                parts = []
                if info.get("exe"):
                    parts.append(str(info["exe"]))
                parts.extend(str(x) for x in (info.get("cmdline") or []))
                for part in parts:
                    text = part.strip().strip('"').lower()
                    if text:
                        refs.append(text)
            except Exception:  # noqa: BLE001
                continue
    except Exception:  # noqa: BLE001
        pass
    return refs


def _referenced_by_process(path: Path, refs: Sequence[str]) -> bool:
    target = str(path).lower()
    return any(target in ref for ref in refs)


def _default_update_busy() -> bool:
    try:
        from videocaptioner.core.update import updater

        return bool(updater.is_downloading_update() or updater.update_helper_pids())
    except Exception:  # noqa: BLE001
        return False


# --------------------------------------------------------------------------- 扫描
def _scan_app_cache(root: Path, busy_reasons: List[str], now: float) -> List[CacheItem]:
    if not root.is_dir():
        return []
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []
    items: List[CacheItem] = []
    busy_reason = ""
    if busy_reasons:
        busy_reason = "任务运行中，应用缓存可能正在使用（" + busy_reasons[0] + "）"
    for entry in entries:
        size, files, mtime, complete = _tree_stats(entry)
        # 应用缓存一律用「真实最后写入时间」：刚 close() 过 SQLite 时 cache.db 的 mtime 会被记账动作刷新
        mtime = _tree_effective_mtime(entry, mtime)
        reason = ""
        if _is_reparse(entry):
            reason = "符号链接/目录联接，已跳过"
        elif not complete:
            reason = "无法完整读取（可能被占用），已跳过"
        elif busy_reason:
            reason = busy_reason
        elif _mtime_recent(mtime, now, RECENT_WRITE_GRACE_S):
            reason = _reason_recent(RECENT_WRITE_GRACE_S) + "，已跳过"
        elif entry.name not in DISKCACHE_DIRS and path_in_use(entry):
            reason = "文件正在被使用，已跳过"
        items.append(
            CacheItem(
                path=str(entry),
                kind=KIND_APP_CACHE,
                label=f"{KIND_LABELS[KIND_APP_CACHE]} · {entry.name}",
                size=size,
                files=files,
                mtime=mtime,
                skip_reason=reason,
            )
        )
    return items


def _tree_effective_mtime(path: Path, fallback: float = 0.0) -> float:
    """整棵树的真实最后写入时间（应用缓存：cache.db 之类的文件若被 close() 刷新过 mtime，用关闭前的值）。

    只看文件，不看目录本身：SQLite 关闭时会删掉 -wal/-shm，目录 mtime 也会被刷新成“现在”，
    那不是数据写入。非 diskcache 子目录里的文件不受 close 记录影响；
    只要有一个文件确实在最近被写过，结果仍是“现在”。
    """
    latest = 0.0
    try:
        if path.is_file():
            return _effective_mtime(path, app_cache=True)
        for dirpath, _dirnames, filenames in os.walk(path, followlinks=False):
            for name in filenames:
                latest = max(latest, _effective_mtime(Path(dirpath) / name, app_cache=True))
    except OSError:
        return fallback
    return latest if latest > 0 else fallback


def _scan_updates(root: Path, updating: bool, now: float, refs: Sequence[str]) -> List[CacheItem]:
    if not root.is_dir():
        return []
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []
    items: List[CacheItem] = []
    for entry in entries:
        size, files, mtime, complete = _tree_stats(entry)
        reason = ""
        if _is_reparse(entry):
            reason = "符号链接/目录联接，已跳过"
        elif not complete:
            reason = "无法完整读取（可能被占用），已跳过"
        elif updating:
            reason = "更新下载/安装进行中，更新包可能正在使用，已跳过"
        elif _referenced_by_process(entry, refs):
            reason = "更新安装程序正在使用，已跳过"
        elif _mtime_recent(mtime, now, UPDATE_RECENT_GRACE_S):
            reason = _reason_recent(UPDATE_RECENT_GRACE_S) + "，已跳过"
        elif path_in_use(entry):
            reason = "文件正在被使用，已跳过"
        items.append(
            CacheItem(
                path=str(entry),
                kind=KIND_UPDATES,
                label=f"{KIND_LABELS[KIND_UPDATES]} · {entry.name}",
                size=size,
                files=files,
                mtime=mtime,
                skip_reason=reason,
            )
        )
    return items


def _is_temp_candidate(entry: Path) -> bool:
    name = entry.name
    if entry.is_dir():
        return any(name.startswith(prefix) for prefix in TEMP_DIR_PREFIXES)
    if not entry.is_file():
        return False
    return any(pattern.match(name) for pattern in TEMP_FILE_PATTERNS)


def _scan_temp(root: Path, now: float, refs: Sequence[str]) -> List[CacheItem]:
    if not root.is_dir():
        return []
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []
    items: List[CacheItem] = []
    for entry in entries:
        try:
            if not _is_temp_candidate(entry):
                continue
        except OSError:
            continue
        size, files, mtime, complete = _tree_stats(entry)
        reason = ""
        if _is_reparse(entry):
            reason = "符号链接/目录联接，已跳过"
        elif not complete:
            reason = "无法完整读取（可能被占用），已跳过"
        elif _referenced_by_process(entry, refs):
            reason = "进程正在使用，已跳过"
        elif path_in_use(entry):
            reason = "文件正在被使用，已跳过"
        elif _mtime_recent(mtime, now, TEMP_RECENT_GRACE_S):
            reason = _reason_recent(TEMP_RECENT_GRACE_S) + "，已跳过"
        items.append(
            CacheItem(
                path=str(entry),
                kind=KIND_TEMP,
                label=f"{KIND_LABELS[KIND_TEMP]} · {entry.name}",
                size=size,
                files=files,
                mtime=mtime,
                skip_reason=reason,
            )
        )
    return items


def _scan_impl(
    appdata_path: Optional[os.PathLike | str] = None,
    temp_dir: Optional[os.PathLike | str] = None,
    *,
    busy_reasons: Iterable[str] = (),
    updating: Optional[bool] = None,
    now: Optional[float] = None,
    referenced_paths: Optional[Iterable[os.PathLike | str]] = None,
) -> Tuple[CacheReport, List[str]]:
    scanned_at = time.time() if now is None else float(now)
    busy = [str(r).strip() for r in busy_reasons if str(r).strip()]
    update_busy = _default_update_busy() if updating is None else bool(updating)
    appdata = Path(appdata_path) if appdata_path is not None else _default_appdata()
    temp = Path(temp_dir) if temp_dir is not None else Path(tempfile.gettempdir())
    refs = _collect_process_references(referenced_paths)
    items: List[CacheItem] = []
    items.extend(_scan_app_cache(appdata / "cache", busy, scanned_at))
    items.extend(_scan_updates(appdata / "updates", update_busy, scanned_at, refs))
    items.extend(_scan_temp(temp, scanned_at, refs))
    return (
        CacheReport(
            items=items,
            scanned_at=scanned_at,
            busy_reasons=busy,
            update_in_progress=update_busy,
        ),
        refs,
    )


def scan_cache(
    appdata_path: Optional[os.PathLike | str] = None,
    temp_dir: Optional[os.PathLike | str] = None,
    *,
    busy_reasons: Iterable[str] = (),
    updating: Optional[bool] = None,
    now: Optional[float] = None,
    referenced_paths: Optional[Iterable[os.PathLike | str]] = None,
) -> CacheReport:
    """扫描缓存并按盘符汇总。只读，不会改动任何文件。"""
    return _scan_impl(
        appdata_path,
        temp_dir,
        busy_reasons=busy_reasons,
        updating=updating,
        now=now,
        referenced_paths=referenced_paths,
    )[0]


# --------------------------------------------------------------------------- 回收站
_SHFILEOPSTRUCTW = None


def _drive_supports_recycle(path: Path) -> bool:
    if os.name != "nt":
        return False
    try:
        anchor = path.anchor
        if not anchor:
            return False
        DRIVE_FIXED = 3
        return int(ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(anchor))) == DRIVE_FIXED
    except Exception:  # noqa: BLE001
        return False


def recycle_paths_to_bin(paths: Sequence[os.PathLike | str]) -> bool:
    """把一批文件/目录移入 Windows 回收站（可还原）。绝不调用永久删除 API。

    返回 SHFileOperation 是否报告成功；调用方应再检查路径是否真的消失。
    非 Windows、非固定磁盘、参数为空 → 返回 False（由调用方跳过并报告）。
    """
    global _SHFILEOPSTRUCTW
    if os.name != "nt" or not paths:
        return False
    targets = [Path(p) for p in paths]
    if any(not p.is_absolute() for p in targets):
        return False
    if any(not _drive_supports_recycle(p) for p in targets):
        return False

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", ctypes.c_void_p),
            ("wFunc", ctypes.c_uint),
            ("pFrom", ctypes.c_wchar_p),
            ("pTo", ctypes.c_wchar_p),
            ("fFlags", ctypes.c_ushort),
            ("fAnyOperationsAborted", ctypes.c_int),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", ctypes.c_wchar_p),
        ]

    _SHFILEOPSTRUCTW = SHFILEOPSTRUCTW
    FO_DELETE = 3
    FOF_SILENT = 0x0004
    FOF_NOCONFIRMATION = 0x0010
    FOF_ALLOWUNDO = 0x0040
    FOF_NOERRORUI = 0x0400
    FOF_NOCONFIRMMKDIR = 0x0200

    buf = ctypes.create_unicode_buffer("\0".join(str(p) for p in targets) + "\0\0")
    op = SHFILEOPSTRUCTW()
    op.hwnd = None
    op.wFunc = FO_DELETE
    op.pFrom = ctypes.cast(buf, ctypes.c_wchar_p)
    op.pTo = None
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_NOERRORUI | FOF_SILENT | FOF_NOCONFIRMMKDIR
    op.fAnyOperationsAborted = 0
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)  # type: ignore[attr-defined]
        shell32.SHFileOperationW.argtypes = [ctypes.POINTER(SHFILEOPSTRUCTW)]
        shell32.SHFileOperationW.restype = ctypes.c_int
        code = int(shell32.SHFileOperationW(ctypes.byref(op)))
    except Exception:  # noqa: BLE001
        return False
    return code == 0 and not op.fAnyOperationsAborted


# --------------------------------------------------------------------------- 清理
def _recheck_item(
    item: CacheItem,
    *,
    busy_reasons: Sequence[str],
    updating: bool,
    now: float,
    refs: Sequence[str],
) -> str:
    p = Path(item.path)
    try:
        if not p.exists():
            return "已不存在（可能被其它程序清理），跳过"
    except OSError:
        return "无法访问，跳过"
    if _is_reparse(p):
        return "符号链接/目录联接，已跳过"
    if not _drive_supports_recycle(p):
        return "所在盘符不支持回收站，已跳过"
    # 重新取一次 mtime：扫描和真正移动之间可能又写入了数据
    _size, _files, fresh_mtime, complete = _tree_stats(p)
    if not complete:
        return "无法完整读取（可能被占用），已跳过"
    if item.kind == KIND_APP_CACHE:
        if busy_reasons:
            return "任务运行中，应用缓存可能正在使用（" + busy_reasons[0] + "）"
        # 用「真实最后写入时间」：本程序刚 close() 过 SQLite 的话 cache.db 的 mtime 会被记账动作刷新，
        # 但那不代表用户数据刚被写入（见 cache.mtime_before_close 的说明）。
        if _mtime_recent(_tree_effective_mtime(p, fresh_mtime), now, RECENT_WRITE_GRACE_S):
            return _reason_recent(RECENT_WRITE_GRACE_S) + "，已跳过"
        if path_in_use(p):
            return "文件正在被使用，已跳过"
    elif item.kind == KIND_UPDATES:
        if updating:
            return "更新下载/安装进行中，更新包可能正在使用，已跳过"
        if _referenced_by_process(p, refs):
            return "更新安装程序正在使用，已跳过"
        if _mtime_recent(fresh_mtime, now, UPDATE_RECENT_GRACE_S):
            return _reason_recent(UPDATE_RECENT_GRACE_S) + "，已跳过"
        if path_in_use(p):
            return "文件正在被使用，已跳过"
    else:
        if _referenced_by_process(p, refs):
            return "进程正在使用，已跳过"
        if path_in_use(p):
            return "文件正在被使用，已跳过"
        if _mtime_recent(fresh_mtime, now, TEMP_RECENT_GRACE_S):
            return _reason_recent(TEMP_RECENT_GRACE_S) + "，已跳过"
    return ""


def clear_cache(
    appdata_path: Optional[os.PathLike | str] = None,
    temp_dir: Optional[os.PathLike | str] = None,
    *,
    busy_reasons: Iterable[str] = (),
    updating: Optional[bool] = None,
    now: Optional[float] = None,
    referenced_paths: Optional[Iterable[os.PathLike | str]] = None,
    cache_hooks: Optional[Tuple[object, object]] = None,
    recycle_fn=None,
) -> CacheClearResult:
    """把当前可安全清理的缓存移入回收站。

    ``cache_hooks`` 是 ``(close_all_caches, reopen_all_caches)``；仅在扫描到应用缓存候选时
    调用——先关闭 SQLite 连接，才能移动 diskcache 目录，移动后必须重开（保持进程内缓存对象可用）。
    ``recycle_fn`` 默认 :func:`recycle_paths_to_bin`，测试可注入。
    """
    scanned_at = time.time() if now is None else float(now)
    busy = [str(r).strip() for r in busy_reasons if str(r).strip()]
    report, refs = _scan_impl(
        appdata_path,
        temp_dir,
        busy_reasons=busy,
        updating=updating,
        now=scanned_at,
        referenced_paths=referenced_paths,
    )
    recycle = recycle_fn or recycle_paths_to_bin
    skipped: List[CacheItem] = [i for i in report.items if not i.clearable]
    candidates: List[CacheItem] = [i for i in report.items if i.clearable]

    closed_caches = False
    hooks = cache_hooks
    if hooks is not None and any(i.kind == KIND_APP_CACHE for i in candidates):
        try:
            hooks[0]()  # type: ignore[operator]
            closed_caches = True
        except Exception as exc:  # noqa: BLE001
            reason = f"无法暂时关闭缓存句柄（{type(exc).__name__}），已跳过"
            for item in list(candidates):
                if item.kind == KIND_APP_CACHE:
                    skipped.append(replace(item, skip_reason=reason))
                    candidates.remove(item)

    confirmed: List[CacheItem] = []
    try:
        for item in candidates:
            reason = _recheck_item(
                item,
                busy_reasons=busy,
                updating=report.update_in_progress,
                now=scanned_at,
                refs=refs,
            )
            if reason:
                skipped.append(replace(item, skip_reason=reason))
            else:
                confirmed.append(item)

        removed: List[CacheItem] = []
        failed: List[CacheItem] = []
        if confirmed:
            try:
                recycle([Path(i.path) for i in confirmed])
            except Exception:  # noqa: BLE001
                pass
            for item in confirmed:
                if not Path(item.path).exists():
                    removed.append(item)
                else:
                    failed.append(replace(item, skip_reason="移入回收站失败（可能仍被占用），已跳过"))
        return CacheClearResult(
            removed=removed,
            skipped=skipped,
            failed=failed,
            moved_bytes=sum(i.size for i in removed),
        )
    finally:
        if closed_caches and hooks is not None:
            try:
                hooks[1]()  # type: ignore[operator]
            except Exception:  # noqa: BLE001
                pass


__all__ = [
    "CacheItem",
    "CacheReport",
    "CacheClearResult",
    "DriveSummary",
    "KindSummary",
    "KIND_APP_CACHE",
    "KIND_UPDATES",
    "KIND_TEMP",
    "KIND_LABELS",
    "DISKCACHE_DIRS",
    "format_size",
    "drive_of",
    "scan_cache",
    "clear_cache",
    "recycle_paths_to_bin",
    "path_in_use",
]
