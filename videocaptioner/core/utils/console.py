"""Console-window suppression helpers for GUI-launched child processes.

The GUI must never show a console (CMD) window for itself or for any child it
spawns (ffmpeg, ffprobe, whisper binaries, aria2c, nvidia-smi, pydub helpers,
...).  Third-party libraries such as ``pydub`` and ``GPUtil`` start console
programs without any hiding flags, so in addition to fixing our own call sites
the GUI installs process-wide defaults for :class:`subprocess.Popen`.
"""

from __future__ import annotations

import os
import subprocess
from contextlib import contextmanager
from typing import Any, Callable, Iterator, Optional

_IS_WINDOWS = os.name == "nt"
_INSTALLED = False
_ORIGINAL_INIT: Optional[Callable[..., Any]] = None
# Last kwargs actually applied by the process-wide default (used by tests).
LAST_APPLIED_KWARGS: dict[str, Any] = {}

# Flags that explicitly ask Windows to create a visible/new console or to
# detach the child from the parent's console; we never override those.
_EXPLICIT_FLAGS = (
    getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
    | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
)


def _hidden_startupinfo() -> Any:
    if not _IS_WINDOWS:
        return None
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = getattr(subprocess, "SW_HIDE", 0)
    return info


def hidden_startupinfo() -> Any:
    """Public alias: a Windows STARTUPINFO configured to hide the window."""
    return _hidden_startupinfo()


def hidden_subprocess_kwargs() -> dict[str, Any]:
    """Return Windows-only kwargs that start a child without any console window."""
    if not _IS_WINDOWS:
        return {}
    return {
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        "startupinfo": _hidden_startupinfo(),
    }


def run_hidden(cmd: Any, **kwargs: Any) -> subprocess.CompletedProcess[Any]:
    """``subprocess.run`` that never opens a console window on Windows."""
    for key, value in hidden_subprocess_kwargs().items():
        kwargs.setdefault(key, value)
    return subprocess.run(cmd, **kwargs)


def popen_hidden(cmd: Any, **kwargs: Any) -> subprocess.Popen[Any]:
    """``subprocess.Popen`` that never opens a console window on Windows."""
    for key, value in hidden_subprocess_kwargs().items():
        kwargs.setdefault(key, value)
    return subprocess.Popen(cmd, **kwargs)


def hide_own_console_window() -> None:
    """Hide the console window of the *current* process if it has one.

    A frozen GUI build uses the Windows GUI subsystem and has no console at
    all.  When the GUI is started through ``python.exe`` (source checkout,
    ``python -m videocaptioner`` or ``videocaptioner gui``) a console window
    may exist; hide it immediately.  Does nothing on non-Windows systems.
    """
    if not _IS_WINDOWS:
        return
    try:
        import ctypes

        # Only touch a console this process already owns; never allocate one.
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        hwnd = kernel32.GetConsoleWindow()
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 0)  # type: ignore[attr-defined]  # SW_HIDE
    except Exception:
        pass


def _apply_hidden_defaults(kwargs: dict[str, Any]) -> None:
    """Fill in hiding flags on a mutable Popen kwargs mapping (in place)."""
    if not _IS_WINDOWS:
        return
    flags = int(kwargs.get("creationflags") or 0)
    if flags & _EXPLICIT_FLAGS:
        return
    kwargs["creationflags"] = flags | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    startupinfo = kwargs.get("startupinfo")
    if startupinfo is None:
        startupinfo = _hidden_startupinfo()
        kwargs["startupinfo"] = startupinfo
    else:
        # Respect a caller-provided STARTUPINFO but make sure the window is hidden.
        try:
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = getattr(subprocess, "SW_HIDE", 0)
        except Exception:
            pass


def install_hidden_subprocess_defaults() -> None:
    """Process-wide default: every ``subprocess.Popen`` hides its console window.

    Idempotent.  Covers third-party helpers (pydub -> ffmpeg/ffprobe,
    GPUtil -> nvidia-smi, yt-dlp internals, ...) that do not pass hiding flags
    themselves.  Calls that explicitly request a new console or detach are left
    untouched.
    """
    global _INSTALLED, _ORIGINAL_INIT
    if not _IS_WINDOWS or _INSTALLED:
        return

    original_init = subprocess.Popen.__init__
    _ORIGINAL_INIT = original_init

    def _hidden_init(self: subprocess.Popen[Any], *args: Any, **kwargs: Any) -> None:
        _apply_hidden_defaults(kwargs)
        LAST_APPLIED_KWARGS.clear()
        LAST_APPLIED_KWARGS.update(kwargs)
        original_init(self, *args, **kwargs)

    subprocess.Popen.__init__ = _hidden_init  # type: ignore[method-assign]
    _INSTALLED = True


@contextmanager
def hidden_subprocess_defaults() -> Iterator[None]:
    """Temporarily install the hidden-window defaults (restores on exit)."""
    was_installed = _INSTALLED
    install_hidden_subprocess_defaults()
    try:
        yield
    finally:
        if not was_installed:
            reset_hidden_subprocess_defaults()


def reset_hidden_subprocess_defaults() -> None:
    """Restore the original ``subprocess.Popen.__init__`` (for tests)."""
    global _INSTALLED, _ORIGINAL_INIT
    if _INSTALLED and _ORIGINAL_INIT is not None:
        subprocess.Popen.__init__ = _ORIGINAL_INIT  # type: ignore[method-assign]
        _INSTALLED = False
        _ORIGINAL_INIT = None
    LAST_APPLIED_KWARGS.clear()
