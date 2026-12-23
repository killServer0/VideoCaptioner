#!/usr/bin/env python3
"""Build the single-file Windows installer for VideoCaptioner (Inno Setup 6).

Steps:
  1. (optional) run ``scripts/build_desktop.py`` to produce ``dist/VideoCaptioner``
  2. compile ``scripts/installer.iss`` with ``ISCC.exe`` -> ``artifacts/VideoCaptioner-Setup-win64-<ver>.exe``
  3. verify the installer exists and print its size / sha256

Usage:
    python scripts/build_installer.py [--version 1.4.2-r1] [--skip-bundle] [--iscc PATH]
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST_DIR = ROOT / "dist" / "VideoCaptioner"
ARTIFACT_DIR = ROOT / "artifacts"
ISS_FILE = ROOT / "scripts" / "installer.iss"


def _find_iscc(explicit: str = "") -> Path:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    env = os.environ.get("ISCC_PATH", "").strip()
    if env:
        candidates.append(Path(env))
    found = shutil.which("ISCC.exe") or shutil.which("iscc")
    if found:
        candidates.append(Path(found))
    for base in (
        os.environ.get("LOCALAPPDATA", ""),
        os.environ.get("ProgramFiles(x86)", ""),
        os.environ.get("ProgramFiles", ""),
    ):
        if base:
            candidates.append(Path(base) / "Programs" / "Inno Setup 6" / "ISCC.exe")
            candidates.append(Path(base) / "Inno Setup 6" / "ISCC.exe")
    # Portable copy kept in the build cache (used on CI when choco/winget is unavailable)
    candidates.append(ROOT / "build" / "inno" / "ISCC.exe")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        "ISCC.exe (Inno Setup 6) not found. Install it first, e.g. "
        "'winget install --id JRSoftware.InnoSetup -e' or 'choco install innosetup -y', "
        "or pass --iscc / set ISCC_PATH."
    )


def _version_numeric(version: str) -> str:
    """Turn '1.4.2-r1' into a 4-part numeric version for the PE version resource."""
    parts = [int(p) for p in re.findall(r"\d+", version)[:4]]
    while len(parts) < 4:
        parts.append(0)
    return ".".join(str(p) for p in parts)


def _dir_size_bytes(path: Path) -> int:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", default="", help="Release version, e.g. 1.4.2-r1")
    parser.add_argument("--skip-bundle", action="store_true", help="Reuse existing dist/VideoCaptioner")
    parser.add_argument("--iscc", default="", help="Path to ISCC.exe")
    args = parser.parse_args()

    sys.path.insert(0, str(ROOT / "scripts"))
    import build_desktop  # noqa: E402

    version = args.version or os.environ.get("VIDEOCAPTIONER_BUILD_VERSION", "") or build_desktop._version()
    if not args.skip_bundle:
        rc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "build_desktop.py"), "--clean", "--version", version],
            cwd=str(ROOT),
        ).returncode
        if rc != 0:
            print("build_desktop.py failed", file=sys.stderr)
            return rc

    if not (DIST_DIR / "VideoCaptioner.exe").is_file() or not (DIST_DIR / "videocaptioner-cli.exe").is_file():
        print(f"Bundle not found under {DIST_DIR}; run build_desktop.py first", file=sys.stderr)
        return 1

    iscc = _find_iscc(args.iscc)
    print(f"ISCC: {iscc}")
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    size_mb = max(1, round(_dir_size_bytes(DIST_DIR) / (1024 * 1024)))
    defines = [
        f"/DAppVersion={version}",
        f"/DAppVersionNumeric={_version_numeric(version)}",
        f"/DAppDir={DIST_DIR}",
        f"/DOutputDir={ARTIFACT_DIR}",
        f"/DAppSizeMB={size_mb}",
    ]
    cmd = [str(iscc), *defines, "/Qp", str(ISS_FILE)]
    print("+ " + " ".join(cmd))
    result = subprocess.run(cmd, cwd=str(ROOT))
    if result.returncode != 0:
        print(f"ISCC failed with exit code {result.returncode}", file=sys.stderr)
        return result.returncode

    expected = ARTIFACT_DIR / f"VideoCaptioner-Setup-win64-{version}.exe"
    if not expected.is_file() or expected.stat().st_size < 1024 * 1024:
        print(f"Installer was not produced: {expected}", file=sys.stderr)
        return 1
    size = expected.stat().st_size
    print(f"Installer: {expected}")
    print(f"  size: {size} bytes ({size / 1024 / 1024:.1f} MB)")
    print(f"  sha256: {_sha256(expected)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
