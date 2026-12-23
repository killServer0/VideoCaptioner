# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller build recipe for the VideoCaptioner desktop bundle.

Two executables share one ``_internal`` directory:

* ``VideoCaptioner.exe`` -- windowed GUI entry (``console=False``, Windows GUI
  subsystem): starting the desktop app never opens a console window.
* ``videocaptioner-cli.exe`` -- console entry for the CLI (``console=True``).
  (Not ``videocaptioner.exe``: Windows file names are case-insensitive, so it
  would collide with ``VideoCaptioner.exe`` and overwrite the GUI bootloader.)

Both are collected into ``dist/VideoCaptioner`` (onedir), which the Inno Setup
installer then packages into a single ``VideoCaptioner-Setup-win64-*.exe``.
"""

import os
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

block_cipher = None

ROOT = Path(SPECPATH)
RUNTIME_DIR = Path(os.environ.get("VIDEOCAPTIONER_DESKTOP_RUNTIME_DIR", ROOT / "build" / "desktop-runtime"))


def _data(src: Path, dest: str):
    return (str(src), dest)


datas = [
    _data(ROOT / "resource" / "assets", "resource/assets"),
    _data(ROOT / "resource" / "fonts", "resource/fonts"),
    _data(ROOT / "resource" / "subtitle_style", "resource/subtitle_style"),
    _data(ROOT / "resource" / "translations", "resource/translations"),
    _data(ROOT / "videocaptioner" / "core" / "prompts", "videocaptioner/core/prompts"),
]

runtime_bin = RUNTIME_DIR / "resource" / "bin"
if runtime_bin.exists():
    datas.append(_data(runtime_bin, "resource/bin"))

hiddenimports = [
    "PyQt5",
    "PyQt5.QtCore",
    "PyQt5.QtGui",
    "PyQt5.QtWidgets",
    "PyQt5.QtMultimedia",
    "PyQt5.QtMultimediaWidgets",
    "PyQt5.QtSvg",
    "PyQt5.sip",
    "openai",
    "requests",
    "edge_tts",
    "diskcache",
    "yt_dlp",
    "modelscope",
    "psutil",
    "json_repair",
    "langdetect",
    "pydub",
    "tenacity",
    "GPUtil",
    "PIL",
    "PIL.Image",
    "PIL.ImageDraw",
    "PIL.ImageFont",
    "fontTools",
    "fontTools.ttLib",
    "videocaptioner.gui_entry",
    "videocaptioner.ui.thread.summary_thread",
    "videocaptioner.core.analysis.summarizer",
    "videocaptioner.core.llm.public_service",
]
hiddenimports += collect_submodules("qfluentwidgets")

excludes = [
    "tkinter",
    "matplotlib",
    "scipy",
    "numpy.testing",
    "pytest",
    "pyright",
    "ruff",
    "test",
    "unittest",
]

def _analyze(entry: str):
    """Run one Analysis per executable: each needs its own bootstrap script."""
    return Analysis(
        [str(ROOT / "videocaptioner" / entry)],
        pathex=[str(ROOT)],
        binaries=[],
        datas=datas,
        hiddenimports=hiddenimports,
        hookspath=[],
        hooksconfig={},
        runtime_hooks=[],
        excludes=excludes,
        win_no_prefer_redirects=False,
        win_private_assemblies=False,
        cipher=block_cipher,
        noarchive=False,
    )


# Windowed GUI analysis: Windows GUI subsystem -> no console window at all.
a_gui = _analyze("gui_entry.py")
pyz_gui = PYZ(a_gui.pure, a_gui.zipped_data, cipher=block_cipher)
gui_exe = EXE(
    pyz_gui,
    a_gui.scripts,
    [],
    exclude_binaries=True,
    name="VideoCaptioner",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

# CLI analysis: console subsystem, only shows a console when explicitly run.
# Name must differ from the GUI exe beyond letter case (Windows is case-insensitive).
a_cli = _analyze("__main__.py")
pyz_cli = PYZ(a_cli.pure, a_cli.zipped_data, cipher=block_cipher)
cli_exe = EXE(
    pyz_cli,
    a_cli.scripts,
    [],
    exclude_binaries=True,
    name="videocaptioner-cli",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

# UPX compression is intentionally disabled to reduce antivirus false positives.
# Both executables share one _internal directory (identical binaries collapse).
coll = COLLECT(
    gui_exe,
    a_gui.binaries,
    a_gui.zipfiles,
    a_gui.datas,
    cli_exe,
    a_cli.binaries,
    a_cli.zipfiles,
    a_cli.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="VideoCaptioner",
)

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="VideoCaptioner.app",
        bundle_identifier="com.weifeng.videocaptioner",
        info_plist={
            "CFBundleName": "VideoCaptioner",
            "CFBundleDisplayName": "VideoCaptioner",
            "NSHighResolutionCapable": True,
        },
    )
