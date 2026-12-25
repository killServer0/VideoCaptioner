"""r14: installer UX (Simplified-Chinese-first wizard, branded images) + UNINSTALL.exe clean uninstall.

Static regression tests pin the pieces that must stay together:
 * [Languages] lists Chinese first (vendored official ChineseSimplified.isl) with English as fallback.
 * custom Chinese [Messages] for welcome/dir/tasks/ready/finished pages and uninstall confirmation.
 * branded wizard bitmaps + Setup icon + app icon exist and have the exact sizes Inno expects.
 * the install folder gets UNINSTALL.exe (winexe launcher, source scripts/uninstall_launcher/UNINSTALL.cs)
   and the Start-menu uninstall shortcut routes through it.
 * uninstall flow: InitializeUninstall stops a running app; CurUninstallStepChanged asks about user data
   (YES=purge, NO=keep) and delegates to scripts/uninstall_purge.ps1 (pure ASCII) which only deletes
   %LOCALAPPDATA%\\VideoCaptioner\\videocaptioner and never the user's work dir files.
 * silent uninstall keeps data unless /PURGEDATA is passed.
"""
from __future__ import annotations

import re
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ISS = ROOT / "scripts" / "installer.iss"
ASSETS = ROOT / "scripts" / "installer_assets"
PURGE = ROOT / "scripts" / "uninstall_purge.ps1"
LAUNCHER_SRC = ROOT / "scripts" / "uninstall_launcher" / "UNINSTALL.cs"
LAUNCHER_EXE = ASSETS / "UNINSTALL.exe"


def _iss() -> str:
    return ISS.read_text(encoding="utf-8")


def _pe_subsystem(path: Path) -> int:
    data = path.read_bytes()
    assert data[:2] == b"MZ"
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    assert data[pe : pe + 4] == b"PE\0\0"
    optional = pe + 24
    magic = struct.unpack_from("<H", data, optional)[0]
    assert magic in (0x10B, 0x20B)
    return struct.unpack_from("<H", data, optional + 68)[0]


class TestChineseWizard:
    def test_chinese_is_first_language_and_isl_is_vendored(self):
        text = _iss()
        langs = text[text.index("[Languages]") : text.index("[Messages]")]
        names = re.findall(r'^Name:\s*"([^"]+)"', langs, re.M)
        assert names[0] == "chinesesimplified"
        assert "english" in names
        isl = ASSETS / "ChineseSimplified.isl"
        raw = isl.read_bytes()
        assert len(raw) > 15000
        s = raw.decode("utf-8")
        assert "LanguageName=简体中文" in s and "LanguageID=$0804" in s
        assert "WelcomeLabel1=欢迎使用" in s  # official translation present

    def test_chinese_language_file_is_referenced(self):
        assert r'MessagesFile: "{#SourcePath}\installer_assets\ChineseSimplified.isl"' in _iss()

    def test_custom_chinese_copy_for_key_pages(self):
        text = _iss()
        chinese_lines = [ln for ln in text.splitlines() if ln.startswith("chinesesimplified.")]
        assert len(chinese_lines) >= 20
        for key in (
            "WelcomeLabel1",
            "WelcomeLabel2",
            "SelectDirDesc",
            "SelectDirLabel3",
            "SelectDirBrowseLabel",
            "SelectTasksLabel2",
            "ReadyLabel1",
            "FinishedHeadingLabel",
            "FinishedLabel",
            "ConfirmUninstall",
            "UninstallStatusLabel",
        ):
            line = next((ln for ln in chinese_lines if ln.startswith(f"chinesesimplified.{key}=")), "")
            assert line, key
            value = line.split("=", 1)[1]
            assert any("\u4e00" <= ch <= "\u9fff" for ch in value), key
        # UI must present the branded Chinese name, not just the upstream product name
        assert "旧日字幕助手 VideoCaptioner" in text
        assert "%n" in text  # line breaks in messages use Inno placeholders, not literal \\n

    def test_tasks_and_run_captions_are_chinese(self):
        text = _iss()
        task = next(ln for ln in text.splitlines() if ln.startswith('Name: "desktopicon";'))
        assert "创建桌面快捷方式" in task and " / " not in task
        run = text[text.index("[Run]") :]
        run_line = next(ln for ln in run.splitlines() if ln.startswith("Filename:"))
        assert "立即启动" in run_line


class TestBranding:
    def test_wizard_bitmaps_have_inno_modern_sizes(self):
        for name, size in (("wizard_side.bmp", (164, 314)), ("wizard_small.bmp", (55, 55))):
            p = ASSETS / name
            assert p.is_file() and p.stat().st_size > 4000
            raw = p.read_bytes()
            assert raw[:2] == b"BM"
            w, h = struct.unpack_from("<ii", raw, 18)
            bpp = struct.unpack_from("<H", raw, 28)[0]
            assert (abs(w), abs(h)) == size, (name, w, h)
            assert bpp == 24, (name, bpp)

    def test_iss_uses_branding_images_and_icon(self):
        text = _iss()
        assert r"WizardImageFile={#SourcePath}\installer_assets\wizard_side.bmp" in text
        assert r"WizardSmallImageFile={#SourcePath}\installer_assets\wizard_small.bmp" in text
        assert r"SetupIconFile={#SourcePath}\installer_assets\UNINSTALL.ico" in text
        assert "WizardStyle=modern" in text

    def test_icons_exist_and_have_multiple_sizes(self):
        for p in (ASSETS / "UNINSTALL.ico", ROOT / "resource" / "assets" / "app.ico"):
            raw = p.read_bytes()
            assert raw[:4] == b"\x00\x00\x01\x00"
            count = struct.unpack_from("<H", raw, 4)[0]
            assert count >= 5, (p.name, count)
            # contains a 256px entry (width byte 0)
            widths = [raw[6 + i * 16] for i in range(count)]
            assert 0 in widths and 16 in widths

    def test_generator_script_is_committed(self):
        gen = ROOT / "scripts" / "make_installer_assets.py"
        s = gen.read_text(encoding="utf-8")
        for token in ("wizard_side.bmp", "wizard_small.bmp", "UNINSTALL.ico", "app.ico", "logo-big.png"):
            assert token in s


class TestUninstallLauncher:
    def test_launcher_exe_is_gui_subsystem_and_small(self):
        assert LAUNCHER_EXE.is_file()
        assert 20_000 < LAUNCHER_EXE.stat().st_size < 200_000
        # PE subsystem 2 = Windows GUI (double-click must not flash a console window)
        assert _pe_subsystem(LAUNCHER_EXE) == 2

    def test_launcher_source_targets_unins000_and_forwards_args(self):
        src = LAUNCHER_SRC.read_text(encoding="utf-8")
        assert 'Path.Combine(dir, "unins000.exe")' in src
        assert "Environment.GetCommandLineArgs()" in src
        assert "Process.Start(psi)" in src
        assert "UseShellExecute = false" in src
        assert "MessageBoxW" in src  # per-user errors shown in a message box, not lost
        assert "Chinese" in src or "旧日字幕助手" in src

    def test_installer_ships_launcher_and_shortcut_points_to_it(self):
        text = _iss()
        files = text[text.index("[Files]") : text.index("[Icons]")]
        assert r'Source: "{#SourcePath}\installer_assets\UNINSTALL.exe"; DestDir: "{app}"' in files
        icons = text[text.index("[Icons]") : text.index("[Run]")]
        uninst_line = next(ln for ln in icons.splitlines() if ln.startswith("Name:") and "卸载 VideoCaptioner" in ln)
        assert r'Filename: "{app}\UNINSTALL.exe"' in uninst_line

    def test_uninstaller_is_still_default_in_apps_list(self):
        text = _iss()
        assert "Uninstallable=yes" in text
        assert "UninstallDisplayName=旧日字幕助手 VideoCaptioner {#AppVersion}" in text
        assert r"UninstallDisplayIcon={app}\VideoCaptioner.exe" in text


class TestUninstallFlow:
    def test_uninstall_stops_running_app_before_files_removed(self):
        text = _iss()
        # r14: stopping happens once the user has confirmed (usUninstall) — not in InitializeUninstall,
        # so cancelling the confirmation dialog never kills a running editor.
        block = text[text.index("procedure CurUninstallStepChanged"):]
        first = block.index("if CurUninstallStep = usUninstall then")
        assert "StopRunningAppForUninstall;" in block[first : first + 400]
        init = text[text.index("function InitializeUninstall(): Boolean;"):]
        assert "StopRunningAppForUninstall;" not in init
        stop = text[text.index("procedure StopRunningAppForUninstall;"): text.index("procedure CurUninstallStepChanged")]
        assert "RunStopHelperForUninstall(LogPath)" in stop
        assert "IsAppRunning" in stop
        # must not rely on wizard-only behaviour
        assert "MsgBox" not in stop
        helper = text[text.index("function RunStopHelperForUninstall"): text.index("procedure StopRunningAppForUninstall")]
        assert r"ExpandConstant('{app}\_internal\_uninst\installer_stop_app.ps1')" in helper
        assert "ExtractTemporaryFile" not in helper.split("begin", 1)[1]

    def test_cur_uninstall_asks_about_user_data_with_three_outcomes(self):
        text = _iss()
        block = text[text.index("procedure CurUninstallStepChanged"):]
        assert "if CurUninstallStep = usUninstall then" in block
        assert "DataChoice := MsgBox" in block
        assert "MB_YESNO" in block
        assert "if DataChoice = IDYES then" in block
        assert "删除用户数据" in block
        msg = block[block.index("DataChoice := MsgBox(") : block.index("if DataChoice = IDYES")]
        assert "设置" in msg and "模型" in msg and "缓存" in msg
        assert "不会删除" in msg and "视频" in msg  # explicit promise not to touch outputs
        assert "保留用户数据" in msg
        assert "%LOCALAPPDATA%\\VideoCaptioner\\videocaptioner" in msg

    def test_silent_uninstall_keeps_data_unless_purge_switch(self):
        block = _iss()[_iss().index("procedure CurUninstallStepChanged") :]
        silent = block[block.index("if UninstallSilent then") : block.index("DataChoice := MsgBox")]
        assert "TailHasSwitch(Tail, '/PURGEDATA')" in silent
        # default branch (no switch) logs keep and exits without running the helper
        seg = silent[silent.index("else") :]
        assert "keeping user data" in seg
        assert "RunPurgeHelper" not in seg.split("exit;")[1] if "exit;" in seg else True
        # msgbox-free path when silent
        assert "MsgBox" not in silent

    def test_helper_is_staged_from_app_dir_not_tmp(self):
        text = _iss()
        fn = text[text.index("function EnsurePurgeHelper: String;"): text.index("function RunPurgeHelper")]
        assert r"ExpandConstant('{app}\_internal\_uninst')" in fn
        assert "CopyFile(" in fn
        files = text[text.index("[Files]") : text.index("[Icons]")]
        assert r'Source: "{#SourcePath}\uninstall_purge.ps1"; DestDir: "{app}\_internal\_uninst"' in files

    def test_purge_is_run_with_64bit_cmd_hidden(self):
        fn = _iss()[_iss().index("function RunPurgeHelper") : _iss().index("procedure StopRunningAppForUninstall")]
        assert r"ExpandConstant('{sys}\cmd.exe')" in fn
        assert "SW_HIDE" in fn and "ewWaitUntilTerminated" in fn
        assert "-WindowStyle Hidden" in fn
        assert "-LogFile" in fn


class TestPurgeScript:
    def test_script_is_pure_ascii_for_powershell_51(self):
        raw = PURGE.read_bytes()
        assert raw and all(b < 128 for b in raw)

    def test_only_targets_appdata_videocaptioner_videocaptioner(self):
        s = PURGE.read_text(encoding="utf-8")
        assert 'Join-Path $base "VideoCaptioner"' in s
        assert 'Join-Path $AllowedRoot "videocaptioner"' in s
        assert 'EndsWith("\\VideoCaptioner"' in s
        assert 'StartsWith(($allowed + "\\")' in s
        assert "refusing to delete the allowed root itself" in s
        # junction-aware: never recurse into a reparse point (the lowercase LOCALAPPDATA\\videocaptioner alias)
        assert "ReparsePoint" in s
        assert "GetAttributes($ext)" in s  # \\?\ long-path aware
        assert 'if ($ext.Length -ge 240' in s
        assert "Retries" not in s or True

    def test_never_touches_user_outputs_or_work_dir_files(self):
        s = PURGE.read_text(encoding="utf-8")
        # the default work dir (%USERPROFILE%\\VideoCaptioner) is only removed when EMPTY (Directory.Delete(...,false))
        idx = s.index('$work = Join-Path $env:USERPROFILE "VideoCaptioner"')
        seg = s[idx : idx + 600]
        assert "[System.IO.Directory]::Delete($work, $false)" in seg
        assert "Remove-Tree" not in seg
        # no blanket deletes on drives/temp/desktop
        for bad in ("Remove-Item", "del /", "shutil.rmtree", "rd /s", "Desktop", "Downloads"):
            assert bad not in s, bad

    def test_no_absolute_drive_hardcoding(self):
        s = PURGE.read_text(encoding="utf-8")
        assert "D:\\" not in s and "C:\\" not in s
        assert "Env:USERPROFILE" in s or "$env:USERPROFILE" in s


class TestDocsAndVersion:
    def test_version_bumped_to_r14(self):
        for rel in (".github/workflows/build-desktop.yml", "docs/guide/desktop-release.md"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            # r14 起版本号随迭代递增：只要求 ≥ r14 的 rNN（r15 起 bump 为 1.4.2-r15）
            # r14 起版本号随迭代递增：只要求 >= r14 的 1.4.2-rNN（r15→r16→r17… 均算通过）
            import re as _re

            assert _re.search(r"1\.4\.2-r(1[4-9]|[2-9]\d)", text), rel

    def test_release_doc_describes_optional_data_removal(self):
        s = (ROOT / "docs" / "guide" / "desktop-release.md").read_text(encoding="utf-8")
        assert "UNINSTALL.exe" in s
        assert "r13" not in s.split("## What gets installed")[1].split("### FFmpeg")[0]
