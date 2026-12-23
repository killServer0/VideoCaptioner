"""Tests for console-window suppression helpers and windowed-GUI plumbing."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from videocaptioner.core.utils import console


@pytest.mark.skipif(os.name != "nt", reason="Windows-only console flags")
class TestConsoleHelpers:
    def test_hidden_kwargs_use_create_no_window_and_sw_hide(self):
        kw = console.hidden_subprocess_kwargs()
        assert kw["creationflags"] == subprocess.CREATE_NO_WINDOW
        assert kw["startupinfo"] is not None
        assert kw["startupinfo"].dwFlags & subprocess.STARTF_USESHOWWINDOW
        assert kw["startupinfo"].wShowWindow == subprocess.SW_HIDE

    def test_apply_defaults_sets_flags(self):
        kw: dict = {}
        console._apply_hidden_defaults(kw)
        assert kw["creationflags"] == subprocess.CREATE_NO_WINDOW
        assert kw["startupinfo"] is not None

    def test_apply_defaults_keeps_existing_flags(self):
        kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        console._apply_hidden_defaults(kw)
        assert kw["creationflags"] == (subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW)

    def test_apply_defaults_respects_explicit_new_console(self):
        kw = {"creationflags": subprocess.CREATE_NEW_CONSOLE}
        console._apply_hidden_defaults(kw)
        assert kw["creationflags"] == subprocess.CREATE_NEW_CONSOLE
        assert "startupinfo" not in kw

    def test_apply_defaults_respects_explicit_detach(self):
        kw = {"creationflags": subprocess.DETACHED_PROCESS}
        console._apply_hidden_defaults(kw)
        assert kw["creationflags"] == subprocess.DETACHED_PROCESS

    def test_apply_defaults_hides_caller_startupinfo(self):
        info = subprocess.STARTUPINFO()
        kw = {"startupinfo": info}
        console._apply_hidden_defaults(kw)
        assert info.dwFlags & subprocess.STARTF_USESHOWWINDOW
        assert info.wShowWindow == subprocess.SW_HIDE

    def test_run_hidden_real_process(self):
        result = console.run_hidden(["cmd", "/c", "echo", "hi"], capture_output=True, text=True)
        assert result.returncode == 0 and "hi" in result.stdout

    def test_popen_hidden_real_process(self):
        proc = console.popen_hidden(["cmd", "/c", "echo", "hey"], stdout=subprocess.PIPE, text=True)
        out, _ = proc.communicate(timeout=20)
        assert proc.returncode == 0 and "hey" in out

    def test_install_defaults_is_process_wide_and_reversible(self):
        try:
            console.reset_hidden_subprocess_defaults()
            console.install_hidden_subprocess_defaults()
            # subprocess.Popen without any flags now hides the window (covers pydub/GPUtil).
            proc = subprocess.Popen(["cmd", "/c", "echo", "patched"], stdout=subprocess.PIPE, text=True)
            out, _ = proc.communicate(timeout=20)
            assert "patched" in out
            assert console.LAST_APPLIED_KWARGS["creationflags"] & subprocess.CREATE_NO_WINDOW
            assert console.LAST_APPLIED_KWARGS["startupinfo"].wShowWindow == subprocess.SW_HIDE
            # idempotent
            console.install_hidden_subprocess_defaults()
        finally:
            console.reset_hidden_subprocess_defaults()
        console.LAST_APPLIED_KWARGS.clear()
        proc = subprocess.Popen(["cmd", "/c", "echo", "restored"], stdout=subprocess.PIPE, text=True)
        out, _ = proc.communicate(timeout=20)
        assert "restored" in out
        assert "creationflags" not in console.LAST_APPLIED_KWARGS

    def test_context_manager_restores(self):
        try:
            with console.hidden_subprocess_defaults():
                proc = subprocess.Popen(["cmd", "/c", "echo", "cm"], stdout=subprocess.PIPE, text=True)
                proc.communicate(timeout=20)
                assert console.LAST_APPLIED_KWARGS["creationflags"] & subprocess.CREATE_NO_WINDOW
        finally:
            console.reset_hidden_subprocess_defaults()


class TestSubprocessCallSitesUseHiddenFlags:
    """Static regression: our own child-process call sites must not flash consoles."""

    def test_no_bare_subprocess_run_in_dubbing_audio(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[1] / "videocaptioner"
        text = (root / "core" / "dubbing" / "audio.py").read_text(encoding="utf-8")
        assert "subprocess.run(" not in text and "subprocess.Popen(" not in text
        assert "run_hidden(" in text

    def test_helper_injects_hidden_kwargs(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[1] / "videocaptioner"
        text = (root / "core" / "utils" / "subprocess_helper.py").read_text(encoding="utf-8")
        assert "hidden_subprocess_kwargs()" in text

    def test_whisper_cpp_popen_hides_window(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[1] / "videocaptioner"
        text = (root / "core" / "asr" / "whisper_cpp.py").read_text(encoding="utf-8")
        assert "startupinfo=hidden_startupinfo()" in text
        assert "subprocess.CREATE_NO_WINDOW" in text

    def test_platform_utils_has_no_cmd_start_fallback(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[1] / "videocaptioner"
        text = (root / "core" / "utils" / "platform_utils.py").read_text(encoding="utf-8")
        assert '["cmd", "/c", "start"' not in text

    def test_gui_main_installs_hidden_defaults(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[1] / "videocaptioner"
        text = (root / "ui" / "main.py").read_text(encoding="utf-8")
        assert "install_hidden_subprocess_defaults()" in text
        assert "hide_own_console_window()" in text

    def test_desktop_spec_uses_windowed_gui_bootloader(self):
        spec = (Path(__file__).resolve().parents[1] / "VideoCaptioner.spec").read_text(encoding="utf-8")
        assert 'name="VideoCaptioner"' in spec and "console=False" in spec
        assert 'name="videocaptioner-cli"' in spec
        assert "upx=False" in spec
        assert "upx=True" not in spec
