"""Run real bundled executables with an isolated home and no developer PATH.

No license bypass or test keys are added to the packaged application. Licensed
work must remain blocked. The separate unit suite tests signed license flows.
"""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time
import uuid

import httpx

ROOT = Path(__file__).resolve().parents[2]
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine", type=Path, default=ROOT / "src-tauri/binaries/electro-engine-x86_64-pc-windows-msvc/electro-engine-x86_64-pc-windows-msvc.exe")
    args = parser.parse_args()
    scratch = Path(tempfile.mkdtemp(prefix="runtime-release-", dir=ROOT / "build"))
    token = str(uuid.uuid4())
    version = json.loads((ROOT / "package.json").read_text())["version"]
    env = {name: os.environ[name] for name in ("SystemRoot", "WINDIR", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP") if name in os.environ}
    env.update(PATH=str(Path(env["SystemRoot"]) / "System32"), ELECTRO_HOME=str(scratch),
               ELECTRO_ENGINE_TOKEN=token, ELECTRO_APP_VERSION=version, HF_HUB_OFFLINE="1")
    for tool in ("ffmpeg", "ffprobe"):
        env[f"ELECTRO_{tool.upper()}"] = str(ROOT / f"src-tauri/binaries/{tool}-x86_64-pc-windows-msvc.exe")
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    results = []
    def passed(name):
        results.append({"case": name, "status": "VERIFIED"})
        print(f"PASS {name}", flush=True)
    log = (scratch / "process-output.log").open("wb")
    process = subprocess.Popen([str(args.engine.resolve()), "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(scratch), env=env, stdout=log, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=3) as client:
            deadline = time.monotonic() + 240
            while time.monotonic() < deadline:
                if process.poll() is not None: raise RuntimeError("Bundled engine exited before health check")
                try:
                    response = client.get("/api/health", headers={"X-Electro-Token": token})
                    if response.status_code == 200: break
                except httpx.HTTPError: pass
                time.sleep(0.3)
            else: raise RuntimeError("Bundled engine health timed out")
            health = response.json()
            assert health["engine"] == "electro-engine" and health["version"] == version
            assert health["session_token"] == token and health["ffmpeg"] and health["face_tracking"]["available"]
            passed("bundled engine, Python, FFmpeg and MediaPipe start with system-only PATH")
            assert client.get("/api/health").status_code == 401
            assert client.post("/api/settings", json={"values": {}}).status_code == 401
            assert client.get("/api/health", headers={"X-Electro-Token": "foreign-token"}).status_code == 401
            passed("unauthenticated local API requests rejected")
            client.headers["X-Electro-Token"] = token
            assert client.get("/api/health", headers={"Origin": "https://attacker.invalid"}).status_code == 403
            passed("untrusted browser origin rejected")
            state = client.get("/api/license/status").raise_for_status().json()
            assert not state["valid"] and not state["has_activation"]
            response = client.post("/api/projects", json={"source_type": "file", "source_value": str(scratch / "missing.mp4")})
            assert response.status_code == 403 and response.json()["detail"]["error"] == "VALID_LICENSE_REQUIRED"
            passed("fresh missing license blocks protected work without a dev bypass")
            assert client.post("/api/license/activate", json={"license_key": "INVALID-TEST-KEY"}).status_code == 400
            assert not client.get("/api/license/status").json()["valid"]
            passed("invalid activation remains unlicensed")
            for path in ("/docs", "/redoc", "/openapi.json"):
                assert client.get(path).status_code == 404
            passed("packaged debug API endpoints disabled")
            # A second engine on the same port must exit rather than claiming
            # readiness from the first listener.
            conflicting = subprocess.Popen([str(args.engine.resolve()), "--host", "127.0.0.1", "--port", str(port)],
                cwd=str(scratch), env=env, stdout=log, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
            try:
                assert conflicting.wait(timeout=90) != 0
            finally:
                if conflicting.poll() is None: conflicting.kill(); conflicting.wait()
            assert process.poll() is None
            assert client.get("/api/health").status_code == 200
            passed("port conflict fails and preserves the existing engine")
        sample = scratch / "media-smoke.mp4"
        subprocess.run([env["ELECTRO_FFMPEG"], "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
            "testsrc2=size=320x240:rate=15", "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(sample)],
            env=env, check=True, capture_output=True, timeout=30, creationflags=NO_WINDOW)
        probe = subprocess.run([env["ELECTRO_FFPROBE"], "-v", "error", "-show_entries", "stream=width,height", "-of", "json", str(sample)],
            env=env, check=True, capture_output=True, timeout=30, creationflags=NO_WINDOW)
        streams = json.loads(probe.stdout)["streams"]
        assert streams[0]["width"] == 320 and streams[0]["height"] == 240
        passed("bundled CPU video encoding and probing without developer tools")
    finally:
        process.terminate()
        try: process.wait(timeout=10)
        except subprocess.TimeoutExpired: process.kill(); process.wait()
        log.close()
    assert token not in (scratch / "logs/engine.log").read_text(encoding="utf-8")
    passed("production engine log omits launch token")
    (scratch / "results.json").write_text(json.dumps({"version": version, "cases": results}, indent=2))
    print(f"Evidence: {scratch / 'results.json'}", flush=True)


if __name__ == "__main__":
    main()
