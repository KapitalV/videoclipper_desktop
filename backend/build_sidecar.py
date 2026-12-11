"""Automated PyInstaller sidecar build (Module 8).

Compiles backend/app.py + all dependent modules into an --onedir bundle and
installs it into src-tauri/binaries/electro-engine-<target-triple>/ with the
entry executable named electro-engine-<target-triple>.exe — the layout the
Tauri v2 shell and resource bundler expect.

Usage (from the repo root or anywhere):
    python backend/build_sidecar.py [--skip-deps] [--audit-build]

Steps:
1. Verify Python 3.11+ and install backend requirements unless --skip-deps.
2. Require an x64 Windows build host and x64 Python interpreter.
3. Fail if required media binaries or public release configuration are missing.
4. Run PyInstaller with all hidden imports / collected packages.
5. Normalize the output directory + exe names to the target triple.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import struct
import subprocess
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
REPO_ROOT = BACKEND_DIR.parent
BINARIES_DIR = REPO_ROOT / "src-tauri" / "binaries"
WORK_DIR = REPO_ROOT / "build" / "pyinstaller"
ENTRY = BACKEND_DIR / "app.py"

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
TARGET_TRIPLE = "x86_64-pc-windows-msvc"


def log(message: str) -> None:
    print(f"[build_sidecar] {message}", flush=True)


def fail(message: str) -> "None":
    log(f"FATAL: {message}")
    sys.exit(1)


def run(command: list, **kwargs) -> subprocess.CompletedProcess:
    log("$ " + " ".join(str(part) for part in command))
    return subprocess.run(command, check=False, **kwargs)


def ensure_python() -> None:
    if sys.version_info < (3, 11):
        fail(f"Python 3.11+ required, found {sys.version.split()[0]}.")
    if sys.platform != "win32":
        fail("Windows x64 sidecars must be built on Windows.")
    if struct.calcsize("P") != 8 or platform.machine().upper() not in ("AMD64", "X86_64"):
        fail("An x64 Python interpreter and Windows x64 build host are required.")


def install_requirements(skip: bool) -> None:
    if skip:
        log("Skipping dependency installation (--skip-deps).")
        return
    result = run([sys.executable, "-m", "pip", "install", "-r", str(BACKEND_DIR / "requirements.txt")])
    if result.returncode != 0:
        fail("pip install failed; fix the output above and retry.")


def resolve_target_triple() -> str:
    """This release supports Windows 10/11 x64 with the MSVC ABI only."""
    return TARGET_TRIPLE


def require_x64_pe(binary: Path) -> None:
    if not binary.is_file():
        fail(f"Required bundled file missing: {binary}")
    with binary.open("rb") as handle:
        header = handle.read(64)
        if len(header) != 64 or header[:2] != b"MZ":
            fail(f"Not a Windows PE binary: {binary}")
        handle.seek(struct.unpack_from("<I", header, 60)[0])
        pe = handle.read(6)
    if pe[:4] != b"PE\x00\x00" or len(pe) != 6 or struct.unpack_from("<H", pe, 4)[0] != 0x8664:
        fail(f"Required x64 PE binary has wrong architecture: {binary}")


def check_media_binaries(triple: str) -> None:
    for tool in ("ffmpeg", "ffprobe"):
        binary = BINARIES_DIR / f"{tool}-{triple}.exe"
        require_x64_pe(binary)
        result = subprocess.run([str(binary), "-version"], capture_output=True, timeout=30, creationflags=CREATE_NO_WINDOW)
        if result.returncode != 0:
            fail(f"Bundled {tool} could not run without external development tools.")
        log(f"Bundled x64 {tool} startup passed.")


def source_fingerprint() -> str:
    digest = hashlib.sha256()
    sources = sorted(path for path in BACKEND_DIR.rglob("*.py")
                     if "tests" not in path.relative_to(BACKEND_DIR).parts and "__pycache__" not in path.parts)
    for source in sources:
        digest.update(source.relative_to(BACKEND_DIR).as_posix().encode())
        digest.update(b"\n")
        digest.update(source.read_bytes())
        digest.update(b"\n")
    return digest.hexdigest()


PYINSTALLER_ARGS = [
    "--noconfirm", "--clean",
    "--onedir",
    "--distpath", str(BINARIES_DIR),
    "--workpath", str(WORK_DIR / "work"),
    "--specpath", str(WORK_DIR),
    "--paths", str(BACKEND_DIR),
    "--add-data", str(BACKEND_DIR / "release-config.json") + os.pathsep + ".",
    "--add-data", str(BACKEND_DIR / "assets" / "fonts") + os.pathsep + "assets/fonts",
    # Uvicorn server machinery (dynamic imports PyInstaller cannot see)
    "--collect-submodules", "uvicorn",
    "--collect-submodules", "anyio",
    "--collect-submodules", "email",
    "--hidden-import", "uvicorn.logging",
    "--hidden-import", "uvicorn.loops",
    "--hidden-import", "uvicorn.loops.auto",
    "--hidden-import", "uvicorn.protocols",
    "--hidden-import", "uvicorn.protocols.http",
    "--hidden-import", "uvicorn.protocols.http.auto",
    "--hidden-import", "uvicorn.protocols.websockets",
    "--hidden-import", "uvicorn.protocols.websockets.auto",
    "--hidden-import", "uvicorn.lifespan",
    "--hidden-import", "uvicorn.lifespan.on",
    "--hidden-import", "sqlmodel",
    "--hidden-import", "sqlalchemy",
    "--hidden-import", "sqlalchemy.dialects.sqlite",
    "--hidden-import", "pydantic",
    "--hidden-import", "httpx",
    "--collect-all", "groq",
    "--hidden-import", "boto3",
    "--hidden-import", "cryptography",
    "--collect-all", "services",
    "--collect-all", "utils",
    # Whisper / media stack (large but fully local inference)
    "--collect-all", "faster_whisper",
    "--collect-all", "ctranslate2",
    "--collect-all", "tokenizers",
    "--collect-all", "onnxruntime",
    "--collect-all", "av",
    "--collect-all", "mediapipe",
    "--collect-all", "cv2",
    # URL ingestion
    "--collect-all", "yt_dlp",
    # Package metadata some wheels require at runtime
    "--copy-metadata", "faster_whisper",
    "--copy-metadata", "ctranslate2",
    # Trim what we do not ship
    "--exclude-module", "tkinter",
    "--exclude-module", "IPython",
    "--exclude-module", "jupyter",
    "--exclude-module", "torch",
    "--exclude-module", "pyannote",
    "--exclude-module", "ultralytics",
]


def build(triple: str) -> None:
    source_hash = source_fingerprint()
    version = json.loads((REPO_ROOT / "package.json").read_text(encoding="utf-8"))["version"]
    engine_name = f"electro-engine-{triple}"
    engine_dir = BINARIES_DIR / engine_name
    engine_exe = engine_dir / f"{engine_name}.exe" if sys.platform == "win32" else engine_dir / engine_name

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--name", engine_name,
        *PYINSTALLER_ARGS,
        str(ENTRY),
    ]
    result = run(cmd)
    if result.returncode != 0:
        fail("PyInstaller failed; fix the output above and retry.")

    if not engine_exe.exists():
        fail(f"Expected binary {engine_exe} was not produced.")
    require_x64_pe(engine_exe)
    internal = engine_dir / "_internal"
    python_dll = internal / f"python{sys.version_info.major}{sys.version_info.minor}.dll"
    for runtime in (python_dll, internal / "vcruntime140.dll", internal / "vcruntime140_1.dll", internal / "msvcp140.dll"):
        require_x64_pe(runtime)
    if (internal / "release-config.json").read_bytes() != (BACKEND_DIR / "release-config.json").read_bytes():
        fail("Packaged release-config.json does not match the build configuration.")

    try:
        smoke = subprocess.run(
            [str(engine_exe), "--self-test-face-tracking"],
            capture_output=True,
            text=True,
            timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env={**os.environ, "ELECTRO_HOME": str(WORK_DIR / "smoke-home"), "ELECTRO_APP_VERSION": version},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        fail(f"Packaged face-tracking smoke test could not run: {exc}")
    if smoke.returncode != 0:
        detail = (smoke.stdout + "\n" + smoke.stderr).strip()[-1000:]
        fail(f"Packaged face-tracking smoke test failed: {detail}")
    log("Packaged MediaPipe face-tracking smoke test passed.")

    if source_fingerprint() != source_hash or json.loads((REPO_ROOT / "package.json").read_text(encoding="utf-8"))["version"] != version:
        fail("Application sources/version changed during the build; rebuild from stable sources.")
    manifest = {
        "app_version": version,
        "target": triple,
        "python_version": sys.version.split()[0],
        "source_sha256": source_hash,
        "release_config_sha256": hashlib.sha256((BACKEND_DIR / "release-config.json").read_bytes()).hexdigest(),
    }
    (engine_dir / "release-build.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    log(f"Sidecar installed successfully at {engine_dir}")
    # Keep diagnostics and the .spec for a release audit. PyInstaller owns only
    # WORK_DIR; do not delete broad paths supplied by a caller.


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the ElectroShorts Python sidecar")
    parser.add_argument("--skip-deps", action="store_true", help="Do not pip install requirements")
    parser.add_argument("--audit-build", action="store_true", help="Allow blank public production configuration for an audit artifact")
    args = parser.parse_args()

    ensure_python()
    version_check = run(["node", str(REPO_ROOT / "scripts" / "version.mjs"), "--check"])
    if version_check.returncode:
        fail("Application version is inconsistent. Run npm run version:sync.")
    config_command = ["node", str(REPO_ROOT / "scripts" / "release-check.mjs"), "--config-only"]
    if args.audit_build:
        config_command.append("--audit-build")
    if run(config_command).returncode:
        fail("Public release configuration is incomplete or invalid.")
    install_requirements(args.skip_deps)
    triple = resolve_target_triple()
    check_media_binaries(triple)
    build(triple)

    log("Done. Run scripts/build-desktop.ps1 for the validated Windows installer.")


if __name__ == "__main__":
    main()
