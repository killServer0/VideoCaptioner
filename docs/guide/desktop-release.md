# Desktop release build

This fork (`killServer0/VideoCaptioner`) ships a Windows desktop build with
**one Setup EXE**: download it, run it, and the GUI starts without installing
Python, FFmpeg or any console window.

## What gets installed

- Installed per user to `%LOCALAPPDATA%\Programs\VideoCaptioner` (no admin/UAC).
- `VideoCaptioner.exe` — the windowed GUI (Windows GUI subsystem; no console
  window while running, and none of its child processes show one either).
- `videocaptioner-cli.exe` — the CLI for scripts, in the same folder (not on the
  desktop). Run it only when you want the command line.
- Desktop shortcut (default checked, can be unchecked), Start menu entries and
  an uninstaller in *Apps & features*.
- User data (settings, cache, models, custom styles) stays in
  `%LOCALAPPDATA%\VideoCaptioner` and is kept across upgrades and uninstalls.

## Local build

```bash
uv sync --frozen
# build tools (not runtime dependencies)
uv pip install --python .venv/Scripts/python.exe pyinstaller static-ffmpeg pefile
# Inno Setup 6 must be installed (winget/choco or from jrsoftware.org)

# 1) PyInstaller onedir bundle + zip; 2) single-file Setup.exe
uv run python scripts/build_desktop.py --clean --version 1.4.2-r13
uv run python scripts/build_installer.py --version 1.4.2-r13 --skip-bundle
# or both steps at once:
uv run python scripts/build_installer.py --version 1.4.2-r13
```

Outputs:

- `dist/VideoCaptioner/VideoCaptioner.exe` (GUI, no console) and
  `dist/VideoCaptioner/videocaptioner-cli.exe` (CLI)
- `artifacts/VideoCaptioner-<version>-windows-x64.zip` (portable onedir)
- `artifacts/VideoCaptioner-Setup-win64-<version>.exe` (the single-file installer,
  Inno Setup 6, `lzma2/max` solid compression)

### FFmpeg fallback chain

`scripts/build_desktop.py::prepare_ffmpeg()` copies `ffmpeg` and `ffprobe` into
`_internal/resource/bin` from the first source that passes a `-version` probe:

1. official `ffmpeg-bin` release zip (pinned URL, sha256 logged/checked)
2. `static-ffmpeg` package (upstream CI path)
3. a working ffmpeg/ffprobe on the build machine's PATH
4. binaries already present in the runtime cache

Override with `VIDEOCAPTIONER_FFMPEG_SOURCE=release|static|system`. If the
bundled binaries are missing or killed by an antivirus at runtime, the app
falls back to ffmpeg on the system PATH and `doctor` prints which one is used.

### Runtime behaviour of the PUBLIC (软件公益模型) provider

- Settings → LLM provider → 软件公益模型: Base URL / API Key / model cards are
  editable, with defaults from v1.3.3 (`https://ddg.bkfeng.top/v1`, `gpt-4o-mini`).
- Daily task quota is local and configurable: `daily_limit` default 30 (`0` =
  unlimited), `max concurrency` default 5, `max batch` default 10. The quota
  counts one unit per task (optimize / translate / summary run) and applies only
  while the provider still uses the default public endpoint; a custom Base URL
  is treated as the user's own service.
- It is a courtesy limit for a shared endpoint, not a security boundary; the
  counter lives in `%LOCALAPPDATA%\VideoCaptioner\public_usage.json`.
- CLI: `VIDEOCAPTIONER_LLM_SERVICE=public` (or `subtitle --llm-service public`)
  enables the same provider; `VIDEOCAPTIONER_PUBLIC_*` variables override its
  settings.

### Version check

The GUI still asks upstream for its latest announcement, but fork builds never
honour `update_required` (upstream can no longer disable pages) and the
"download" link points to this fork's releases page. Builds carry a fork version
such as `1.4.2-r13`.

## CI and releases

`.github/workflows/build-desktop.yml` builds on:

- `windows-latest` — PyInstaller bundle, packaged-app smoke test (CLI, bundled
  ffmpeg soft/hard subtitle rendering with a restored style preset, windowed GUI
  auto-exit check), Inno Setup installer; uploads `Setup.exe` and the zip as
  artifacts. On `v*` tags the `Setup.exe` and zip are attached to the fork's
  GitHub Release.
- `macos-15-intel` — bundle zip only (no installer).

The PyPI workflow still publishes the Python package and uploads the
wheel/sdist to the same release.

## Notes

- The installer and executables are **not code-signed**; Windows SmartScreen may
  warn on first run ("Unknown publisher").
- UPX is disabled in the spec to reduce antivirus false positives.
- Windows file names are case-insensitive, so the CLI executable is
  `videocaptioner-cli.exe` (not `videocaptioner.exe`, which would overwrite the
  GUI executable `VideoCaptioner.exe`).
