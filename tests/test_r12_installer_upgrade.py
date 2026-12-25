"""r12: installer upgrade/running-professionalism guard regression tests.

These tests pin the facts behind https://github.com/killServer0/VideoCaptioner/pull/13 (r11):
 * [Icons] Name captions must not contain "/" (Inno treats the text before "/" as a real subdir and
   IPersistFile::Save fails 0x80070003). Every caption must also stay unique and still carry the
   brand wording expected by r10 tests.
 * Stable AppId + UsePreviousAppDir => upgrade installs in place.
 * CloseApplications must stay off: the installer itself asks the user (with a confirmation to
   stop the app) instead of RestartManager silently closing or killing old versions.
 * PrepareToInstall must detect running old/new versions via tasklist + mutex and offer to stop
   them only after explicit confirmation; silent mode must never kill the app automatically.
 * The stop helper (scripts/installer_stop_app.ps1) must be pure ASCII (Windows PowerShell 5.1
   reads BOM-less scripts as ANSI) and must stop watchdogs before tasks and only target
   VideoCaptioner.exe / videocaptioner-cli.exe and their descendants.
 * single_instance.py must hold a named Local mutex for the lifetime of GUI/CLI processes.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ISS = ROOT / "scripts" / "installer.iss"
STOP_PS1 = ROOT / "scripts" / "installer_stop_app.ps1"
SINGLE = ROOT / "videocaptioner" / "core" / "utils" / "single_instance.py"


def _icon_lines():
    text = ISS.read_text(encoding="utf-8")
    m = re.search(r"^\[Icons\]\s*$(.*?)(?=^\[|\Z)", text, re.M | re.S)
    assert m, "[Icons] section missing"
    lines = []
    for raw in m.group(1).splitlines():
        line = raw.strip()
        if line.startswith("Name:"):
            lines.append(line)
    return lines


class TestInstallerShortcuts:
    def test_no_slash_in_icon_names(self):
        for line in _icon_lines():
            name = re.match(r'Name:\s*"([^"]+)"', line).group(1)
            caption = name.split("\\", 1)[1] if "\\" in name else name
            assert "/" not in caption and "\\" not in caption, line
            # slash must not appear inside the whole literal either (old r1-r11 bug)
            assert "/" not in name, line

    def test_uninstall_and_cli_help_icons_exist(self):
        names = [re.match(r'Name:\s*"([^"]+)"', line).group(1) for line in _icon_lines()]
        assert any("卸载 VideoCaptioner" in n for n in names)
        assert any("命令行帮助" in n for n in names)
        assert len(names) == len(set(names)), "duplicate icon names would overwrite each other"

    def test_icon_captions_unique_within_each_folder(self):
        # Desktop and Start-menu icons may share the caption "VideoCaptioner" (different folders);
        # inside one folder captions (case-insensitive, as Windows filesystems) must be unique.
        import collections

        per_folder: dict[str, list[str]] = collections.defaultdict(list)
        for line in _icon_lines():
            name = re.match(r'Name:\s*"([^"]+)"', line).group(1)
            folder, caption = name.rsplit("\\", 1)
            per_folder[folder.lower()].append(caption.lower())
        for folder, caps in per_folder.items():
            assert len(caps) == len(set(caps)), folder

    def test_icons_targets_exist_in_file_section(self):
        lines = _icon_lines()
        # GUI shortcut -> {app}\VideoCaptioner.exe
        assert any("VideoCaptioner.exe" in line and "{{" not in line for line in lines)
        # uninstaller shortcut: r12 pointed at {uninstallexe}; r14 routes through the in-app UNINSTALL.exe launcher
        assert any(("{uninstallexe}" in line) or ("UNINSTALL.exe" in line) for line in lines)
        assert any("videocaptioner-cli.exe" in line and "--help" in line for line in lines)


class TestInstallerUpgradeSemantics:
    def test_stable_app_id_and_previous_dir(self):
        text = ISS.read_text(encoding="utf-8")
        assert "AppId={{7B1E4C1A-6D0E-4B8B-9E3C-5F0A2D9C4E61}" in text
        assert "UsePreviousAppDir=yes" in text
        assert "DefaultDirName={localappdata}\\Programs\\VideoCaptioner" in text
        assert "DisableDirPage=no" in text

    def test_restart_manager_does_not_kill_old_version(self):
        text = ISS.read_text(encoding="utf-8")
        assert re.search(r"^CloseApplications=no$", text, re.M)
        # r11's AppMutex was a placeholder never held by the app; must not come back
        assert not re.search(r"^AppMutex=", text, re.M)

    def test_code_has_running_check_with_manual_retry_and_confirmed_stop(self):
        text = ISS.read_text(encoding="utf-8")
        assert "function PrepareToInstall(" in text
        assert "function IsAppRunning: Boolean;" in text
        assert "IsImageRunning('VideoCaptioner.exe')" in text
        assert "IsImageRunning('videocaptioner-cli.exe')" in text
        assert "MB_YESNOCANCEL" in text, "must offer explicit confirmation before stopping app"
        assert "请手动退出" in text or "我已手动退出" in text
        assert "IDCANCEL" in text
        assert "IDYES" in text

    def test_silent_mode_refuses_to_kill_app(self):
        text = ISS.read_text(encoding="utf-8")
        # WizardSilent branch must come before the interactive stop confirmation in PrepareToInstall
        prep = text[text.index("function PrepareToInstall("):]
        prep = prep[: prep.index("procedure CleanLegacyBrokenStartMenuDirs")]
        silent_pos = prep.index("if WizardSilent then")
        yes_pos = prep.index("if Choice = IDYES then")
        assert silent_pos < yes_pos
        silent_block = prep[silent_pos : silent_pos + 600]
        assert "abort" in silent_block.lower() or "exit" in silent_block.lower()
        assert "RunStopHelper" not in silent_block, "silent setup must not stop the app by itself"

    def test_previous_version_detection_and_ready_note(self):
        text = ISS.read_text(encoding="utf-8")
        assert "FindPreviousInstall" in text
        assert "DisplayVersion" in text
        assert "Inno Setup: App Path" in text or "FileExists(ExpandConstant('{app}\\VideoCaptioner.exe'))" in text
        assert "检测到已安装旧版本" in text
        assert "原位覆盖升级" in text

    def test_legacy_broken_start_menu_dirs_cleaned(self):
        text = ISS.read_text(encoding="utf-8")
        assert "CleanLegacyBrokenStartMenuDirs" in text
        assert "卸载 VideoCaptioner" in text
        assert "VideoCaptioner 命令行帮助" in text
        assert "CurStepChanged(CurStep: TSetupStep)" in text

    def test_stop_helper_embedded_not_installed_into_app(self):
        text = ISS.read_text(encoding="utf-8")
        m = re.search(r"^\[Files\]\s*$(.*?)(?=^\[|\Z)", text, re.M | re.S)
        files = m.group(1)
        helper_lines = [ln for ln in files.splitlines() if "installer_stop_app.ps1" in ln and not ln.strip().startswith(";")]
        # r12: the install-time helper is embedded (dontcopy) and extracted to {tmp} only on demand.
        embedded = [ln for ln in helper_lines if "dontcopy" in ln]
        assert embedded, helper_lines
        assert 'DestDir: "{tmp}"' in embedded[0]
        # r14: the uninstaller cannot call ExtractTemporaryFile, so one extra copy is shipped under
        # {app}\_internal\_uninst only (never loose in the {app} root).
        for ln in helper_lines:
            if ln not in embedded:
                assert 'DestDir: "{app}\\_internal\\_uninst"' in ln, ln
        assert "ExtractTemporaryFile('installer_stop_app.ps1')" in text

    def test_helper_invocation_uses_hidden_window_and_log(self):
        text = ISS.read_text(encoding="utf-8")
        assert "SW_HIDE" in text
        assert "installer_stop_app.ps1" in text
        assert "vc_stop_app.log" in text or "LogPath" in text


class TestStopHelperScript:
    def test_script_is_pure_ascii_for_powershell_51(self):
        raw = STOP_PS1.read_bytes()
        assert all(b < 128 for b in raw), "non-ASCII bytes break Windows PowerShell 5.1 on BOM-less .ps1"

    def test_watchdogs_stopped_before_tasks(self):
        text = STOP_PS1.read_text(encoding="utf-8")
        # patterns for watchdog detection and target names must exist
        assert "watchdog" in text.lower()
        assert "videocaptioner-cli.exe" in text.lower()
        assert "videocaptioner.exe" in text.lower()
        # ordering: watchdog loop appears before root/children kill
        wd_pos = text.index("stopping watchdog")
        child_pos = text.index("stopping child")
        assert wd_pos < child_pos

    def test_only_targets_own_processes_and_descendants(self):
        text = STOP_PS1.read_text(encoding="utf-8")
        assert "Is-TargetName" in text
        # must not use taskkill /IM with broad names or kill by name only
        assert "taskkill" not in text.lower()
        assert "Get-Descendants" in text
        assert "ParentProcessId" in text
        # must not delete user data
        assert "Remove-Item" not in text
        assert "del " not in text.lower()


class TestRunningMarker:
    def test_mutex_name_matches_installer(self):
        iss = ISS.read_text(encoding="utf-8")
        assert "OldDayVideoCaptioner.AppRunning" in iss
        assert "OldDayVideoCaptioner.AppRunning" in SINGLE.read_text(encoding="utf-8")

    def test_marker_lifecycle_on_windows(self):
        import sys

        from videocaptioner.core.utils.single_instance import hold_running_mutex

        if sys.platform != "win32":
            return
        import ctypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenMutexW.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_wchar_p]
        k32.OpenMutexW.restype = ctypes.c_void_p
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle.restype = ctypes.c_int
        name = "Local\\OldDayVideoCaptioner.AppRunning"

        def exists():
            h = k32.OpenMutexW(0x00100000, 0, name)
            if h:
                k32.CloseHandle(h)
                return True
            return False

        # Note: in a pytest process the mutex may already not exist; hold/release is reference-counted.
        m1 = hold_running_mutex()
        assert m1.active and exists()
        m2 = hold_running_mutex()
        m1.release()
        assert exists(), "reference still held by m2"
        m2.release()
        # do not assert non-existence here if another test/host process holds it; only that
        # release did not throw and marker inactive
        assert not m1.active and not m2.active

    def test_gui_and_cli_attach_marker_sources(self):
        gui = (ROOT / "videocaptioner" / "ui" / "main.py").read_text(encoding="utf-8")
        cli = (ROOT / "videocaptioner" / "cli" / "main.py").read_text(encoding="utf-8")
        assert "attach_to_process_lifetime" in gui
        assert "attach_to_process_lifetime" in cli
        assert "args.command not in (\"gui\", \"watchdog\")" in cli


class TestInstallerScriptSanity:
    def test_installer_still_mentions_old_day_brand(self):
        text = ISS.read_text(encoding="utf-8")
        assert "旧日字幕助手" in text
        assert "卡卡字幕助手" not in text

    def test_no_old_slash_captions_left(self):
        # Only [Icons] Name: lines matter; comments may still mention the old broken caption for history.
        icons = "\n".join(_icon_lines())
        assert "卸载 VideoCaptioner / Uninstall" not in icons
        assert "命令行帮助 / CLI help" not in icons
        assert "(Uninstall)" in icons and "(CLI help)" in icons
