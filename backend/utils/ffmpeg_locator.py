"""Locates the FFmpeg/FFProbe executables bundled with the ElectroShorts build.

Resolution order:
  1. ELECTRO_FFMPEG / ELECTRO_FFPROBE environment overrides
  2. PyInstaller bundle dir (sys._MEIPASS)          -- onefile builds
  3. Directory next to the running executable       -- onedir builds
  4. src-tauri/binaries layout (development, run from source)
  5. System PATH
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Optional

_TARGET_TRIPLE = "x86_64-pc-windows-msvc"
_FALLBACK_TRIPLE = "x86_64-pc-windows-msvc"


def _exe(name: str) -> str:
    return f"{name}.exe" if sys.platform == "win32" else name


def _candidates(base: Path, name: str) -> list:
    triple = _TARGET_TRIPLE if sys.platform == "win32" else _FALLBACK_TRIPLE
    return [
        base / _exe(f"{name}-{triple}"),
        base / triple / _exe(name),
        base / _exe(name),
    ]


def _search_dirs() -> list:
    dirs = []
    meipass = getattr(sys, "_MEIPASS", None)  # PyInstaller onefile
    if meipass:
        dirs.append(Path(meipass) / "binaries")
        dirs.append(Path(meipass))
    if getattr(sys, "frozen", False):
        executable_dir = Path(sys.executable).parent
        dirs.append(executable_dir / "binaries")
        dirs.append(executable_dir)
        # The development and installed onedir layouts keep the engine in
        # binaries/electro-engine-<triple>/ and FFmpeg beside that folder.
        dirs.append(executable_dir.parent / "binaries")
        dirs.append(executable_dir.parent)
        dirs.append(executable_dir.parent.parent)
    else:
        # Source-only development discovery never leaks into installed builds.
        repo = Path(__file__).resolve().parents[2]
        dirs.append(repo / "src-tauri" / "binaries")
    return dirs


def locate(tool: str) -> Optional[str]:
    """Return an absolute path to ffmpeg.exe / ffprobe.exe or None."""
    if tool not in ("ffmpeg", "ffprobe"):
        raise ValueError(f"unknown tool: {tool}")

    env_override = os.environ.get(f"ELECTRO_{tool.upper()}")
    if env_override:
        if Path(env_override).is_file():
            return str(Path(env_override).resolve())
        if getattr(sys, "frozen", False):
            return None

    for base in _search_dirs():
        for candidate in _candidates(base, tool):
            if candidate.is_file():
                return str(candidate)

    return None if getattr(sys, "frozen", False) else shutil.which(tool)


def ffmpeg() -> str:
    path = locate("ffmpeg")
    if not path:
        raise FileNotFoundError(
            "ffmpeg not found. Expected bundled binary "
            f"{_exe('ffmpeg-' + _TARGET_TRIPLE)} inside src-tauri/binaries/."
        )
    return path


def ffprobe() -> str:
    path = locate("ffprobe")
    if not path:
        raise FileNotFoundError(
            "ffprobe not found. Expected bundled binary "
            f"{_exe('ffprobe-' + _TARGET_TRIPLE)} inside src-tauri/binaries/."
        )
    return path
