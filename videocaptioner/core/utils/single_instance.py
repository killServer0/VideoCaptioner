"""进程运行标记：供安装程序判断是否有 VideoCaptioner 正在运行（r12）。

安装器（Inno Setup `[Code]`）在覆盖安装前用两种方式检测旧实例：
  1. `tasklist` 按镜像名查找 `VideoCaptioner.exe` / `videocaptioner-cli.exe`（覆盖不创建互斥量的旧版本）；
  2. `CheckForMutexes` 检查本模块创建的命名互斥量（覆盖进程名被改名/转发启动等场景）。

本模块只在 GUI 主入口和真实 CLI 命令执行期间持有互斥量/标记文件：
  * `hold_running_mutex()` 返回一个句柄对象，持有期间进程存活则命名互斥量存在；进程退出（含崩溃）由内核自动释放。
  * 设计与安装器解耦：互斥量名必须与 `scripts/installer.iss` 中 `IsAppMutexHeld` 保持一致。
  * 失败（非 Windows / 权限异常）一律静默降级，绝不影响正常功能。

同一次测试/同进程内多次调用会复用已持有的句柄（引用计数），最后一次 release 时才真正 CloseHandle。
"""

from __future__ import annotations

import atexit
import sys
import threading
from typing import Optional

APP_MUTEX_NAME = "OldDayVideoCaptioner.AppRunning"
_ERROR_ALREADY_EXISTS = 183

_lock = threading.Lock()
_handle: Optional[int] = None
_refs = 0


def _kernel32():
    import ctypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    k32.CreateMutexW.restype = ctypes.c_void_p
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    k32.CloseHandle.restype = ctypes.c_int
    return k32


def _release_all() -> None:
    global _handle, _refs
    with _lock:
        if _handle:
            try:
                _kernel32().CloseHandle(_handle)
            except Exception:  # noqa: BLE001
                pass
            _handle = None
            _refs = 0


atexit.register(_release_all)


class RunningMarker:
    """持有应用运行互斥量的句柄；`release()` 或进程退出时失效。"""

    def __init__(self) -> None:
        self._active = False

    @property
    def active(self) -> bool:
        return self._active

    def release(self) -> None:
        global _refs
        if not self._active:
            return
        self._active = False
        with _lock:
            if _refs > 0:
                _refs -= 1
                if _refs == 0 and _handle:
                    try:
                        _kernel32().CloseHandle(_handle)
                    except Exception:  # noqa: BLE001
                        pass

    def __enter__(self) -> "RunningMarker":
        return self

    def __exit__(self, *exc) -> None:
        self.release()


def hold_running_mutex(name: str = APP_MUTEX_NAME) -> RunningMarker:
    """获取（或复用）应用运行互斥量。非 Windows / 失败时返回未激活的标记，不抛异常。"""
    global _handle, _refs
    marker = RunningMarker()
    if sys.platform != "win32":
        return marker
    try:
        with _lock:
            k32 = _kernel32()
            if not _handle:
                h = k32.CreateMutexW(None, 0, "Local\\" + name)
                if not h:
                    return marker
                _handle = h
            _refs += 1
            marker._active = True
    except Exception:  # noqa: BLE001
        return marker
    return marker


def attach_to_process_lifetime() -> RunningMarker:
    """在 GUI 主入口调用：互斥量随进程存活，直至进程退出（atexit 正常收尾）。"""
    return hold_running_mutex()
