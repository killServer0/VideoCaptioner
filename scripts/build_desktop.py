#!/usr/bin/env python3
"""Build a desktop bundle for the current platform with PyInstaller.

Produces ``dist/VideoCaptioner/`` (onedir) containing:

* ``VideoCaptioner.exe``  -- windowed GUI (no console window), default entry
* ``videocaptioner-cli.exe``  -- CLI entry (console; the name must not collide
  with ``VideoCaptioner.exe`` on case-insensitive Windows file systems)

and an ``artifacts/VideoCaptioner-<version>-<platform>.zip`` archive.

FFmpeg binaries are bundled under ``_internal/resource/bin`` with a layered
fallback chain (see ``prepare_ffmpeg``): official release zip -> static-ffmpeg
-> system ffmpeg -> existing runtime cache.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC_FILE = ROOT / "VideoCaptioner.spec"
BUILD_DIR = ROOT / "build"
DIST_DIR = ROOT / "dist"
ARTIFACT_DIR = ROOT / "artifacts"
RUNTIME_DIR = BUILD_DIR / "desktop-runtime"
FFMPEG_DEBUG_DIR = BUILD_DIR / "ffmpeg"

# Official "ffmpeg-bin" release from the upstream project (kept as a pinned URL).
FFMPEG_RELEASE_URLS = {
    "Windows": "https://github.com/WEIFENG2333/VideoCaptioner/releases/download/ffmpeg-bin/ffmpeg-windows-x64.zip",
    "Darwin": "https://github.com/WEIFENG2333/VideoCaptioner/releases/download/ffmpeg-bin/ffmpeg-macos-x64.zip",
}
FFMPEG_ZIP_NAMES = {
    "Windows": ("ffmpeg.exe", "ffprobe.exe"),
    "Darwin": ("ffmpeg", "ffprobe"),
    "Linux": ("ffmpeg", "ffprobe"),
}
FFMPEG_DOWNLOAD_TIMEOUT = 600
# sha256 of the pinned Windows zip observed during this fork's build validation.
FFMPEG_RELEASE_SHA256 = {
    "Windows": "0802571ee811215dc26c635ba54eb4080e59c9446fd9b5cf9ca35ad3f0f953ee",
}


def _run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    print("+ " + " ".join(str(part) for part in cmd))
    return subprocess.run(cmd, cwd=str(ROOT), check=True, **kwargs)


def _version(explicit: str = "") -> str:
    """Resolve the build version: explicit -> env -> package metadata -> git."""
    explicit = (explicit or os.environ.get("VIDEOCAPTIONER_BUILD_VERSION", "")).strip()
    if explicit:
        return explicit
    try:
        import importlib.metadata

        return importlib.metadata.version("videocaptioner").lstrip("v")
    except Exception:
        pass
    try:
        result = subprocess.run(
            [sys.executable, "-m", "hatchling", "version"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        return result.stdout.strip().lstrip("v")
    except Exception:
        result = subprocess.run(
            ["git", "describe", "--tags", "--match", "v*", "--always"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip().lstrip("v")
    return "0.0.0-dev"


def ensure_version_file(version: str) -> None:
    version_file = ROOT / "videocaptioner" / "_version.py"
    content = f'__version__ = "{version}"\n'
    if version_file.exists() and version_file.read_text(encoding="utf-8") == content:
        pass
    else:
        version_file.write_text(content, encoding="utf-8")
        print(f"Generated {version_file.relative_to(ROOT)} ({version})")
    # r16：把版本号另写两份 ——
    #   * resource/version.txt：随包分发（VideoCaptioner.spec 把它放进 _internal/resource），
    #     安装程序据此识别「已安装的旧版本」（即使注册表卸载项丢了也能认出来，见 installer.iss）；
    #   * build/version_windows.txt：PyInstaller EXE(version=...) 用的版本资源，写入 GUI/CLI exe 的
    #     FileVersion/ProductVersion（资源管理器属性、Inno 的 VersionInfo 均可读）。
    marker = ROOT / "resource" / "version.txt"
    if not marker.exists() or marker.read_text(encoding="utf-8").strip() != version:
        marker.write_text(version + "\n", encoding="utf-8")
    write_windows_version_file(version)


def _version_tuple(version: str) -> tuple[int, int, int, int]:
    """'1.4.2-r16' -> (1, 4, 2, 16)。"""
    nums = [int(p) for p in re.findall(r"\d+", version)]
    nums = (nums + [0, 0, 0, 0])[:4]
    return (nums[0], nums[1], nums[2], nums[3])


def write_windows_version_file(version: str) -> Path:
    """r16：生成 PyInstaller 的 VSVersionInfo 文本（build/version_windows.txt）。"""
    vt = _version_tuple(version)
    tup = f"({vt[0]}, {vt[1]}, {vt[2]}, {vt[3]})"
    vt_text = f"{vt[0]}.{vt[1]}.{vt[2]}.{vt[3]}"
    escaped = version.replace("'", "")
    text = f"""# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={tup},
    prodvers={tup},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable(
        '080404b0',
        [StringStruct('CompanyName', '旧日字幕助手 (killServer0 fork)'),
         StringStruct('FileDescription', '旧日字幕助手 VideoCaptioner'),
         StringStruct('FileVersion', '{vt_text}'),
         StringStruct('InternalName', 'VideoCaptioner'),
         StringStruct('OriginalFilename', 'VideoCaptioner.exe'),
         StringStruct('ProductName', '旧日字幕助手 VideoCaptioner'),
         StringStruct('ProductVersion', '{escaped}'),
         StringStruct('LegalCopyright', 'Based on Weifeng2333 VideoCaptioner')])
    ]),
    VarFileInfo([VarStruct('Translation', [2052, 1200])])
  ]
)
"""
    out = BUILD_DIR / "version_windows.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    # 用 UTF-8 写（PyInstaller 的 load_version_info_from_text_file 以 UTF-8 读取）
    if not out.exists() or out.read_text(encoding="utf-8") != text:
        out.write_text(text, encoding="utf-8")
    try:
        shown = out.relative_to(ROOT)
    except ValueError:
        shown = out
    print(f"Generated {shown} ({version})")
    return out


def clean() -> None:
    """Remove previous build outputs but keep downloaded ffmpeg caches for reuse."""
    keep = {BUILD_DIR / "ffmpeg-release", BUILD_DIR / "static-ffmpeg"}
    for path in [BUILD_DIR, DIST_DIR, ARTIFACT_DIR]:
        if path.exists():
            if path != BUILD_DIR:
                print(f"Removing {path.relative_to(ROOT)}")
                shutil.rmtree(path)
                continue
            for child in sorted(path.iterdir()):
                if child in keep:
                    continue
                print(f"Removing {child.relative_to(ROOT)}")
                if child.is_dir():
                    shutil.rmtree(child)
                else:
                    child.unlink()


def _is_usable(exe: Path, expected_name: str) -> bool:
    """Run ``exe -version`` and confirm it really is a working ffmpeg/ffprobe."""
    if not exe.is_file() or exe.stat().st_size < 1024:
        return False
    try:
        if os.name == "nt":
            exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
        else:
            exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
        result = subprocess.run(
            [str(exe), "-version"],
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out = (result.stdout or "") + (result.stderr or "")
        return result.returncode == 0 and expected_name in out.lower()
    except Exception as exc:  # noqa: BLE001 - probe failure just disqualifies the source
        print(f"  ffmpeg probe failed for {exe}: {exc}")
        return False


def _try_release_zip(runtime_bin: Path) -> bool:
    """Source 1: official ffmpeg-bin release zip (pinned URL, sha256 logged)."""
    url = FFMPEG_RELEASE_URLS.get(platform.system())
    if not url:
        return False
    cache = BUILD_DIR / "ffmpeg-release"
    cache.mkdir(parents=True, exist_ok=True)
    archive = cache / url.rsplit("/", 1)[-1]
    try:
        if not archive.is_file() or archive.stat().st_size < 1024 * 1024:
            print(f"[ffmpeg] downloading {url}")
            tmp = archive.with_suffix(".part")
            request = urllib.request.Request(url, headers={"User-Agent": "VideoCaptioner-build"})
            with urllib.request.urlopen(request, timeout=FFMPEG_DOWNLOAD_TIMEOUT) as response, open(tmp, "wb") as out:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
            tmp.replace(archive)
        if zipfile.is_zipfile(archive):
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            print(f"[ffmpeg] release zip {archive.name} sha256={digest}")
            expected = FFMPEG_RELEASE_SHA256.get(platform.system(), "")
            if expected and digest != expected:
                print(f"[ffmpeg] release zip sha256 mismatch (expected {expected}); falling back")
                return False
            with zipfile.ZipFile(archive) as zf:
                zf.extractall(cache / "extracted")
            wanted = FFMPEG_ZIP_NAMES.get(platform.system(), ("ffmpeg", "ffprobe"))
            for base in [cache / "extracted", cache / "extracted" / "ffmpeg"]:
                if not base.exists():
                    continue
                for name in wanted:
                    matches = list(base.rglob(name))
                    if not matches:
                        continue
                    src = matches[0]
                    dst = runtime_bin / name
                    shutil.copy2(src, dst)
            if all(_is_usable(runtime_bin / name, name.split(".")[0]) for name in wanted):
                print("[ffmpeg] source=release ok")
                return True
            print("[ffmpeg] release zip did not contain usable binaries; falling back")
    except Exception as exc:  # noqa: BLE001 - any failure falls back to the next source
        print(f"[ffmpeg] release zip source failed: {exc}")
    return False


def _try_static_ffmpeg(runtime_bin: Path) -> bool:
    """Source 2: existing static-ffmpeg PyPI path used by upstream CI."""
    try:
        from static_ffmpeg.run import (
            get_or_fetch_platform_executables_else_raise,
            get_platform_key,
        )
    except ImportError:
        print("[ffmpeg] static-ffmpeg is not installed; skipping source")
        return False
    try:
        cache_dir = BUILD_DIR / "static-ffmpeg" / get_platform_key()
        cache_dir.mkdir(parents=True, exist_ok=True)
        ffmpeg, ffprobe = get_or_fetch_platform_executables_else_raise(download_dir=str(cache_dir))
        for src in [Path(ffmpeg), Path(ffprobe)]:
            dst = runtime_bin / src.name
            if dst.exists():
                dst.chmod(dst.stat().st_mode | stat.S_IWRITE)
            shutil.copy2(src, dst)
        wanted = ["ffmpeg" + (".exe" if os.name == "nt" else ""), "ffprobe" + (".exe" if os.name == "nt" else "")]
        if all(_is_usable(runtime_bin / name, name.split(".")[0]) for name in wanted):
            print("[ffmpeg] source=static-ffmpeg ok")
            return True
    except Exception as exc:  # noqa: BLE001 - network/download errors fall back
        print(f"[ffmpeg] static-ffmpeg source failed: {exc}")
    return False


def _try_system_ffmpeg(runtime_bin: Path) -> bool:
    """Source 3: a working ffmpeg/ffprobe on the build machine's PATH."""
    names = FFMPEG_ZIP_NAMES.get(platform.system(), ("ffmpeg", "ffprobe"))
    found: list[Path] = []
    for name in names:
        candidate = shutil.which(name)
        if not candidate or not _is_usable(Path(candidate), name.split(".")[0]):
            print(f"[ffmpeg] system {name} not usable; skipping source")
            return False
        found.append(Path(candidate))
    for src in found:
        shutil.copy2(src, runtime_bin / src.name)
    print(f"[ffmpeg] source=system ({', '.join(str(p) for p in found)}) ok")
    return True


def _try_existing_runtime(runtime_bin: Path) -> bool:
    """Last resort: binaries already present in the runtime cache from an earlier build."""
    names = FFMPEG_ZIP_NAMES.get(platform.system(), ("ffmpeg", "ffprobe"))
    if all(_is_usable(runtime_bin / name, name.split(".")[0]) for name in names):
        print("[ffmpeg] source=existing runtime cache ok")
        return True
    return False


def prepare_ffmpeg() -> None:
    """Fetch ffmpeg/ffprobe into ``build/desktop-runtime/resource/bin`` with fallbacks.

    Source order (override with ``VIDEOCAPTIONER_FFMPEG_SOURCE=release|static|system``):
    1. official ``ffmpeg-bin`` release zip (pinned, sha256 logged)
    2. ``static-ffmpeg`` package (upstream CI behaviour)
    3. system ``ffmpeg``/``ffprobe`` on PATH
    4. whatever already exists in the runtime cache

    Each source is verified by running ``-version`` before it is accepted.
    """
    runtime_bin = RUNTIME_DIR / "resource" / "bin"
    runtime_bin.mkdir(parents=True, exist_ok=True)
    names = FFMPEG_ZIP_NAMES.get(platform.system(), ("ffmpeg", "ffprobe"))
    for name in names:
        dst = runtime_bin / name
        if dst.exists():
            try:
                dst.chmod(dst.stat().st_mode | stat.S_IWRITE)
                dst.unlink()
            except OSError:
                pass

    preferred = os.environ.get("VIDEOCAPTIONER_FFMPEG_SOURCE", "").strip().lower()
    chain = {
        "release": [_try_release_zip],
        "static": [_try_static_ffmpeg],
        "system": [_try_system_ffmpeg],
    }.get(preferred, [_try_release_zip, _try_static_ffmpeg, _try_system_ffmpeg])
    chain = list(chain) + [_try_existing_runtime]
    for source in chain:
        try:
            if source(runtime_bin):
                FFMPEG_DEBUG_DIR.mkdir(parents=True, exist_ok=True)
                (FFMPEG_DEBUG_DIR / "source.txt").write_text(source.__name__ + "\n", encoding="utf-8")
                for name in names:
                    dst = runtime_bin / name
                    print(f"Bundled {dst.relative_to(ROOT)} ({dst.stat().st_size / 1024 / 1024:.1f} MB)")
                return
        except Exception as exc:  # noqa: BLE001 - keep trying the remaining sources
            print(f"[ffmpeg] {source.__name__} raised: {exc}")
    raise RuntimeError(
        "Could not obtain usable ffmpeg/ffprobe from any source "
        "(release zip, static-ffmpeg, system PATH, runtime cache). "
        "Install ffmpeg on PATH or fix network access and retry."
    )


def build_pyinstaller() -> None:
    env = os.environ.copy()
    env["VIDEOCAPTIONER_DESKTOP_RUNTIME_DIR"] = str(RUNTIME_DIR)
    _run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            str(SPEC_FILE),
            "--noconfirm",
            "--distpath",
            str(DIST_DIR),
            "--workpath",
            str(BUILD_DIR / "pyinstaller"),
        ],
        env=env,
    )


def _platform_tag() -> str:
    system = platform.system().lower()
    machine = platform.machine().lower().replace("amd64", "x64").replace("x86_64", "x64")
    if system == "darwin":
        system = "macos"
    return f"{system}-{machine}"


def _pe_subsystem(exe: Path) -> int:
    """Return the PE optional-header Subsystem value (2=GUI, 3=CUI)."""
    import pefile

    pe = pefile.PE(str(exe), fast_load=True)
    return pe.OPTIONAL_HEADER.Subsystem


def verify_bundle() -> None:
    bundle = DIST_DIR / "VideoCaptioner"
    exe_suffix = ".exe" if platform.system() == "Windows" else ""
    cli_exe = bundle / f"videocaptioner-cli{exe_suffix}"
    gui_exe = bundle / f"VideoCaptioner{exe_suffix}"
    for exe in (cli_exe, gui_exe):
        if not exe.exists():
            raise RuntimeError(f"Executable not found: {exe}")

    data_root = bundle / "_internal"
    required = [
        data_root / "resource" / "assets" / "logo.png",
        data_root / "resource" / "fonts" / "NotoSansSC-Regular.ttf",
        data_root / "resource" / "subtitle_style" / "ass-default.json",
        data_root / "resource" / "bin" / f"ffmpeg{exe_suffix}",
        data_root / "resource" / "bin" / f"ffprobe{exe_suffix}",
        data_root / "resource" / "subtitle_style" / "ass-bidao.json",
    ]
    missing = [str(path.relative_to(ROOT)) for path in required if not path.exists()]
    if missing:
        raise RuntimeError("Missing bundled resources:\n  - " + "\n  - ".join(missing))

    if platform.system() == "Windows":
        gui_subsystem = _pe_subsystem(gui_exe)
        cli_subsystem = _pe_subsystem(cli_exe)
        print(f"PE subsystem: VideoCaptioner.exe={gui_subsystem} (expect 2=GUI), videocaptioner-cli.exe={cli_subsystem} (expect 3=CUI)")
        if gui_subsystem != 2:
            raise RuntimeError(f"VideoCaptioner.exe must use the Windows GUI subsystem (got {gui_subsystem})")
        if cli_subsystem != 3:
            raise RuntimeError(f"videocaptioner-cli.exe must use the Windows console subsystem (got {cli_subsystem})")
    print(f"Verified desktop bundle: {bundle.relative_to(ROOT)}")


def _archive_dir(source: Path, archive: Path) -> None:
    archive.parent.mkdir(parents=True, exist_ok=True)
    if archive.exists():
        archive.unlink()
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file in sorted(source.rglob("*")):
            if file.is_file():
                zf.write(file, file.relative_to(source.parent))
    print(f"Created {archive.relative_to(ROOT)}")


def archive(version: str) -> None:
    bundle = DIST_DIR / "VideoCaptioner"
    tag = _platform_tag()
    _archive_dir(bundle, ARTIFACT_DIR / f"VideoCaptioner-{version}-{tag}.zip")
    app = DIST_DIR / "VideoCaptioner.app"
    if app.exists():
        _archive_dir(app, ARTIFACT_DIR / f"VideoCaptioner-{version}-{tag}-app.zip")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clean", action="store_true", help="Remove build/dist/artifacts first")
    parser.add_argument("--no-archive", action="store_true", help="Build and verify without creating zip archives")
    parser.add_argument("--version", default="", help="Override build version (e.g. 1.4.2-r1)")
    args = parser.parse_args()

    version = _version(args.version)
    print(f"Build version: {version}")
    if args.clean:
        clean()
    ensure_version_file(version)
    prepare_ffmpeg()
    build_pyinstaller()
    verify_bundle()
    if not args.no_archive:
        archive(version)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
