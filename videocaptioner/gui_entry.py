"""Frozen GUI entry point for the windowed ``VideoCaptioner.exe``.

Built with ``console=False`` (Windows GUI subsystem) so launching the desktop
application never creates a console window.  The CLI stays available through
the separately named ``videocaptioner.exe`` built from ``videocaptioner/__main__.py``.
"""

import sys


def _show_fatal_error(exc: BaseException) -> None:
    """Best-effort error dialog when the GUI fails before/without a window."""
    try:
        import ctypes

        message = f"VideoCaptioner failed to start:\n{type(exc).__name__}: {exc}"
        ctypes.windll.user32.MessageBoxW(None, message, "VideoCaptioner", 0x10)
    except Exception:
        pass


def main() -> None:
    try:
        from videocaptioner.ui.main import main as gui_main

        gui_main()
    except SystemExit:
        raise
    except Exception as exc:  # pragma: no cover - last-resort reporting
        try:
            from videocaptioner.core.utils.logger import setup_logger

            setup_logger("VideoCaptioner").exception("GUI failed to start: %s", exc)
        except Exception:
            pass
        _show_fatal_error(exc)
        sys.exit(1)


if __name__ == "__main__":
    main()
