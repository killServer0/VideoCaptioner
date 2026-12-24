#!/usr/bin/env python3
"""Run real packaged-app smoke tests against a desktop bundle."""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def _configure_stdio() -> None:
    """Windows CI runners default to cp1252; never crash printing commands with CJK args."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _run(cmd: list[str], *, env: dict[str, str] | None = None, cwd: Path | None = None) -> subprocess.CompletedProcess:
    print("+ " + " ".join(str(part) for part in cmd), flush=True)
    return subprocess.run(cmd, cwd=str(cwd) if cwd else None, env=env, check=True, text=True)


def _find_executable(bundle: Path) -> Path:
    if bundle.is_file():
        return bundle
    candidates = []
    if platform.system() == "Windows":
        candidates.append(bundle / "VideoCaptioner.exe")
    else:
        candidates.append(bundle / "VideoCaptioner")
        candidates.append(bundle / "VideoCaptioner.app" / "Contents" / "MacOS" / "VideoCaptioner")
    for candidate in candidates:
        if candidate.exists():
            return candidate
    raise FileNotFoundError(f"VideoCaptioner executable not found under {bundle}")


def _find_cli_executable(bundle: Path) -> Path | None:
    """Console CLI entry shipped next to the windowed GUI executable."""
    if not bundle.is_dir():
        return None
    exe_name = "videocaptioner-cli.exe" if platform.system() == "Windows" else "videocaptioner-cli"
    candidate = bundle / exe_name
    return candidate if candidate.exists() else None


def _find_bundled_tool(bundle: Path, name: str) -> Path:
    exe_name = f"{name}.exe" if platform.system() == "Windows" else name
    candidates = [
        bundle / "_internal" / "resource" / "bin" / exe_name,
        bundle / "resource" / "bin" / exe_name,
        bundle / "VideoCaptioner.app" / "Contents" / "Frameworks" / "resource" / "bin" / exe_name,
        bundle / "VideoCaptioner.app" / "Contents" / "Resources" / "resource" / "bin" / exe_name,
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    system_tool = shutil.which(name)
    if system_tool:
        return Path(system_tool)
    raise FileNotFoundError(f"{name} not found in bundle or PATH")


def _write_sample_srt(path: Path) -> None:
    path.write_text(
        "1\n"
        "00:00:00,100 --> 00:00:01,400\n"
        "Hello from VideoCaptioner.\n\n"
        "2\n"
        "00:00:01,500 --> 00:00:02,600\n"
        "这是一条真实合成测试字幕。\n",
        encoding="utf-8",
    )


def _create_sample_video(ffmpeg: Path, output: Path) -> None:
    _run([
        str(ffmpeg),
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=640x360:rate=24",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=880:sample_rate=44100",
        "-t",
        "3",
        "-pix_fmt",
        "yuv420p",
        "-c:v",
        "libx264",
        "-c:a",
        "aac",
        "-shortest",
        "-y",
        str(output),
    ])


def _duration(ffprobe: Path, media: Path) -> float:
    result = subprocess.run([
        str(ffprobe),
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "json",
        str(media),
    ], check=True, capture_output=True, text=True)
    data = json.loads(result.stdout)
    return float(data["format"]["duration"])


def main() -> int:
    _configure_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", help="Path to dist/VideoCaptioner or an executable")
    parser.add_argument("--expected-version", default="", help="Fail unless `<cli> --version` reports this version")
    args = parser.parse_args()

    bundle = Path(args.bundle).resolve()
    exe = _find_executable(bundle)
    cli_exe = _find_cli_executable(bundle) or exe
    ffmpeg = _find_bundled_tool(bundle, "ffmpeg")
    ffprobe = _find_bundled_tool(bundle, "ffprobe")

    with tempfile.TemporaryDirectory(prefix="videocaptioner-smoke-") as tmp:
        tmp_path = Path(tmp)
        env = os.environ.copy()
        env["PATH"] = os.defpath
        env["VIDEOCAPTIONER_LLM_API_KEY"] = ""
        env["VIDEOCAPTIONER_TTS_API_KEY"] = ""
        # r9：整套冒烟（CLI + GUI）都使用一次性的隔离用户数据目录，绝不读写真实用户的
        # settings.json / jobs/journal.json / logs（r7/r8 的 GUI 冒烟曾写进真实 journal）。
        smoke_profile = tmp_path / "appdata"
        smoke_profile.mkdir(parents=True, exist_ok=True)
        env["VIDEOCAPTIONER_APPDATA"] = str(smoke_profile)

        video = tmp_path / "sample.mp4"
        subtitle = tmp_path / "sample.srt"
        soft_out = tmp_path / "sample-soft.mp4"
        hard_out = tmp_path / "sample-hard.mp4"
        _write_sample_srt(subtitle)
        _create_sample_video(ffmpeg, video)

        version_result = subprocess.run(
            [str(cli_exe), "--version"], env=env, check=True, capture_output=True, text=True
        )
        reported = (version_result.stdout or "").strip()
        print(f"+ {cli_exe.name} --version -> {reported}")
        if args.expected_version and args.expected_version not in reported:
            raise RuntimeError(f"Unexpected version: {reported!r} (expected {args.expected_version!r})")
        _run([str(cli_exe), "style"], env=env)
        _run([str(cli_exe), "doctor", "--json"], env=env)
        _run([
            str(cli_exe),
            "synthesize",
            str(video),
            "-s",
            str(subtitle),
            "--subtitle-mode",
            "soft",
            "-o",
            str(soft_out),
            "-q",
        ], env=env)
        _run([
            str(cli_exe),
            "synthesize",
            str(video),
            "-s",
            str(subtitle),
            "--subtitle-mode",
            "hard",
            "--quality",
            "low",
            "--style",
            "毕导科普风",
            "-o",
            str(hard_out),
            "-q",
        ], env=env)

        for output in [soft_out, hard_out]:
            if not output.exists() or output.stat().st_size <= 0:
                raise RuntimeError(f"Expected output was not created: {output}")
            seconds = _duration(ffprobe, output)
            if seconds < 2.5:
                raise RuntimeError(f"Output duration is unexpectedly short: {output} ({seconds:.2f}s)")
            print(f"Verified {output.name}: {output.stat().st_size} bytes, {seconds:.2f}s")

        _smoke_gui(exe, env)

    return 0


def _smoke_gui(exe: Path, env: dict[str, str]) -> None:
    """Start the windowed GUI, let it show its window, then quit via the smoke timer."""
    gui_env = dict(env)
    gui_env["VIDEOCAPTIONER_SMOKE_EXIT_MS"] = "2500"
    print(f"+ GUI smoke: {exe} (auto-exit after showing the main window, isolated profile)")
    result = subprocess.run([str(exe)], env=gui_env, timeout=180, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"GUI smoke failed: exit code {result.returncode}\n{result.stderr[-2000:]}")
    journal = Path(gui_env["VIDEOCAPTIONER_APPDATA"]) / "jobs" / "journal.json"
    if not journal.exists():
        raise RuntimeError(f"GUI smoke did not use the isolated profile: missing {journal}")
    print(f"Verified isolated smoke profile: {journal}")
    print("Verified windowed GUI: started and exited cleanly (exit 0)")


if __name__ == "__main__":
    raise SystemExit(main())
