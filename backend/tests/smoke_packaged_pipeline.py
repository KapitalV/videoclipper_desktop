"""Run an isolated, real-media Offline pipeline and verify SSE reconnection.

Example: python backend/tests/smoke_packaged_pipeline.py --model <cached Whisper directory>
Uses only a temporary ELECTRO_HOME under build/ and never the user's vault/database.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx


def main():
    root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--source", type=Path, default=root / "output/youtube-eDjiMyXvOng-short-01.mp4")
    parser.add_argument("--license-key-env", default="ELECTRO_TEST_LICENSE_KEY", help="Environment variable containing a legitimate test license for the configured server")
    args = parser.parse_args()
    test_license = os.environ.get(args.license_key_env, "")
    if not test_license:
        parser.error("Full pipeline smoke requires a legitimate test license and configured signed-license server. Set the named environment variable; no development bypass is supported.")
    release_config = json.loads((root / "backend/release-config.json").read_text(encoding="utf-8"))
    license_host = urlsplit(release_config.get("license_api_url", "")).hostname
    if not license_host or not release_config.get("license_public_key"):
        parser.error("Configure the signed-license service and rebuild the engine before this smoke test.")
    assert (args.model / "model.bin").is_file(), "Pass a cached Whisper model directory"
    assert args.source.is_file()
    (root / "build").mkdir(exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix="reliability-smoke-", dir=root / "build"))
    engine = root / "src-tauri/binaries/electro-engine-x86_64-pc-windows-msvc/electro-engine-x86_64-pc-windows-msvc.exe"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = dict(os.environ)
    env.pop(args.license_key_env, None)
    token = str(uuid.uuid4())
    env.update(ELECTRO_HOME=str(scratch), ELECTRO_ENGINE_TOKEN=token, ELECTRO_WHISPER_MODEL=str(args.model),
               HF_HUB_OFFLINE="1", HTTPS_PROXY="http://127.0.0.1:1", HTTP_PROXY="http://127.0.0.1:1",
               NO_PROXY=f"127.0.0.1,localhost,{license_host}")
    # Keep the smoke run deterministic on integrated-graphics development PCs.
    env.update(OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", CT2_INTER_THREADS="1", CT2_INTRA_THREADS="1")
    # If routing regresses, requests fail locally instead of reaching a provider.
    env.update(GEMINI_API_KEY="invalid-offline-test-key", GROQ_API_KEY="invalid-offline-test-key")
    log = (scratch / "engine.log").open("w", encoding="utf-8")
    process = subprocess.Popen([str(engine), "--host", "127.0.0.1", "--port", str(port)],
                               env=env, stdout=log, stderr=subprocess.STDOUT,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    print(f"Smoke engine started; isolated output: {scratch}", flush=True)
    activated = False
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", headers={"X-Electro-Token": token}, timeout=180, trust_env=False) as client:
            deadline = time.monotonic() + 90
            while True:
                try:
                    health = client.get("/api/health").raise_for_status().json()
                    break
                except httpx.HTTPError:
                    if process.poll() is not None or time.monotonic() > deadline:
                        raise RuntimeError(f"Engine did not start; see {scratch / 'engine.log'}")
                    time.sleep(0.5)
            assert health["ffmpeg"] and health["face_tracking"]["available"]
            activation = client.post("/api/license/activate", json={"license_key": test_license}).raise_for_status().json()
            assert activation["valid"], "Use a valid test license; the production gate must stay enabled"
            activated = True
            settings = client.post("/api/settings", json={"values": {
                "processing_mode": "offline", "ollama_base_url": "https://offline-guard.invalid/v1",
                "gemini_api_key": "invalid-offline-test-key", "groq_api_key": "invalid-offline-test-key",
            }}).raise_for_status().json()
            assert settings["has_gemini_key"] and settings["has_groq_key"]
            created = client.post("/api/projects", json={"source_type": "file", "source_value": str(args.source.resolve()),
                "title": "Reliability smoke", "output_format": "9:16", "processing_mode": "offline", "priority_clip_count": 1,
            }).raise_for_status().json()
            job_id, project_id = created["job_id"], created["project_id"]
            received = []
            with client.stream("GET", f"/api/jobs/{job_id}/events") as response:
                response.raise_for_status()
                for line in response.iter_lines():
                    if line.startswith("data: "):
                        event = json.loads(line[6:])
                        received.append(event)
                        if event["type"] in ("clip", "done", "error"):
                            break  # disconnect before the render; intentionally miss subsequent events
            assert received[-1]["type"] == "clip", received[-1]
            cursor = received[-1]["event_id"]
            print(f"Disconnected after event {cursor}; waiting for real rendering", flush=True)
            deadline = time.monotonic() + 240
            while True:
                project = client.get(f"/api/projects/{project_id}").raise_for_status().json()
                if project["status"] in ("ready", "partial", "error"):
                    break
                if time.monotonic() > deadline:
                    raise TimeoutError("Pipeline did not finish")
                time.sleep(0.5)
            replay = client.get(f"/api/jobs/{job_id}/events?after_event_id={cursor}").raise_for_status().text
            recovered = [json.loads(line[6:]) for line in replay.splitlines() if line.startswith("data: ")]
            assert recovered[-1]["type"] == "done", recovered[-1]
            assert [e["event_id"] for e in recovered] == list(range(cursor + 1, recovered[-1]["event_id"] + 1))
            assert any(e["type"] == "clip" and e["clip"]["status"] == "ready" for e in recovered)
            assert project["status"] == "ready", project.get("error")
            assert all(c["detection_provider"] == "Local Heuristic" for c in project["clips"])
            assert not any("with gemini" in e.get("message", "").lower() or "Using Groq" in e.get("message", "") for e in received + recovered)
            videos = []
            for clip in project["clips"]:
                path = Path(clip["video_path"])
                assert path.is_file() and Path(clip["thumb_path"]).is_file()
                probe = subprocess.run([str(root / "src-tauri/binaries/ffprobe-x86_64-pc-windows-msvc.exe"), "-v", "error",
                    "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "json", str(path)],
                    capture_output=True, text=True, check=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                geometry = json.loads(probe.stdout)["streams"][0]
                assert geometry == {"width": 1080, "height": 1920}
                subprocess.run([str(root / "src-tauri/binaries/ffmpeg-x86_64-pc-windows-msvc.exe"), "-v", "error", "-xerror",
                    "-i", str(path), "-f", "null", "-"], capture_output=True, check=True, timeout=90,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                videos.append({"path": str(path), **geometry})
            summary = {"status": "passed", "face_tracking": health["face_tracking"], "ready_clips": len(videos),
                       "provider": "Local Heuristic", "recovered_events": len(recovered), "outputs": videos}
            (scratch / "verification.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
            print(json.dumps(summary, indent=2), flush=True)
    finally:
        # Release the disposable instance's device slot on the real test server.
        if activated and process.poll() is None:
            try:
                with httpx.Client(base_url=f"http://127.0.0.1:{port}", headers={"X-Electro-Token": token}, timeout=30, trust_env=False) as client:
                    client.post("/api/license/deactivate").raise_for_status()
            except httpx.HTTPError:
                print("Test activation cleanup failed; release its device slot through the test server.", flush=True)
        # Terminate only the engine launched by this smoke test and its children.
        if process.poll() is None:
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            process.wait(timeout=15)
        log.close()


if __name__ == "__main__":
    main()
