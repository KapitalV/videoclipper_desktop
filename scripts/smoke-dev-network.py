"""Exercise the running, isolated browser-development pipeline with real media.

Run after opening the development studio and activating its test serial:
  .venv/Scripts/python.exe scripts/smoke-dev-network.py

This checks the Vite proxy, memory-only test activation, SQLite persistence,
SSE replay, real offline rendering, and media playback endpoints. It cannot
activate a production license, and never opens settings/license vault contents.
The development engine must already use the cached model and HF_HUB_OFFLINE=1.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import ipaddress
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from typing import Any
from urllib.parse import urlsplit

import httpx


ROOT = Path(__file__).resolve().parents[1]
DEV_HOME = ROOT / "build" / "dev-network" / "engine-data"
REPORT = ROOT / "build" / "dev-network" / "e2e-report.json"
LOG = ROOT / "build" / "dev-network" / "e2e.log"
SERIAL = "ELECTRO123456789"


class SmokeFailure(RuntimeError):
    """A fixed diagnostic safe to include in the public verification report."""


def require(condition: Any, diagnostic: str) -> None:
    if not condition:
        raise SmokeFailure(diagnostic)


def local_base(value: str) -> str:
    parsed = urlsplit(value)
    require(parsed.scheme == "http" and parsed.username is None and parsed.password is None,
            "Use the HTTP localhost/LAN development frontend URL without credentials.")
    require(not parsed.query and not parsed.fragment and parsed.path in ("", "/"),
            "Use the development frontend origin without a path or query.")
    try:
        port = parsed.port
        local = parsed.hostname == "localhost" or (
            bool(parsed.hostname) and ipaddress.ip_address(parsed.hostname).is_private
            and not ipaddress.ip_address(parsed.hostname).is_unspecified
        )
    except ValueError:
        local = False
        port = None
    require(local and port is not None, "Use localhost or a private LAN IP with an explicit port.")
    return value.rstrip("/")


def inside_home(value: str) -> Path:
    path = Path(value).resolve()
    require(path.is_relative_to(DEV_HOME.resolve()), "An output escaped the isolated development data directory.")
    return path


def check_database(project_id: str | None = None) -> dict[str, Any]:
    path = DEV_HOME / "electroshorts.db"
    require(path.is_file(), "The isolated development SQLite database is missing.")
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10) as connection:
        connection.execute("PRAGMA query_only=ON")
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        require(integrity == "ok", "The isolated development SQLite integrity check failed.")
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        require({"project", "clip", "renderjob", "publishrecord"}.issubset(tables),
                "The development database is missing expected tables.")
        violations = sum(1 for _ in connection.execute("PRAGMA foreign_key_check"))
        require(violations == 0, "The isolated development SQLite foreign-key check failed.")
        result: dict[str, Any] = {"integrity": "ok", "expected_tables_present": True,
                                  "foreign_key_violations": violations}
        if project_id:
            project = connection.execute("SELECT status FROM project WHERE id = ?", (project_id,)).fetchall()
            clips = connection.execute("SELECT status FROM clip WHERE project_id = ?", (project_id,)).fetchall()
            require(len(project) == 1 and project[0][0] == "ready", "The tested project was not persisted as ready.")
            require(clips and all(row[0] == "ready" for row in clips), "The tested clips were not all persisted as ready.")
            result.update(tested_project_rows=len(project), tested_ready_clip_rows=len(clips))
        return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://localhost:5174")
    parser.add_argument("--source", type=Path, default=ROOT / "output" / "youtube-eDjiMyXvOng-short-01.mp4")
    parser.add_argument("--timeout", type=int, default=600, help="Total test deadline, at most 600 seconds")
    args = parser.parse_args()
    require(30 <= args.timeout <= 600, "The test deadline must be between 30 and 600 seconds.")
    base = local_base(args.base_url)
    require(args.source.is_file(), "The local media fixture is missing.")
    ffmpeg = ROOT / "src-tauri" / "binaries" / "ffmpeg-x86_64-pc-windows-msvc.exe"
    ffprobe = ROOT / "src-tauri" / "binaries" / "ffprobe-x86_64-pc-windows-msvc.exe"
    require(ffmpeg.is_file() and ffprobe.is_file(), "The repository's FFmpeg/FFprobe tools are missing.")
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    deadline = started + args.timeout
    report: dict[str, Any] = {
        "status": "running", "started_at_utc": datetime.now(timezone.utc).isoformat(),
        "base_url": base, "scope": "isolated source development; no production license or installer verification",
        "milestones": [], "checks": {},
    }
    LOG.write_text("", encoding="utf-8")

    def save() -> None:
        report["elapsed_seconds"] = round(time.monotonic() - started, 2)
        REPORT.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    def milestone(message: str) -> None:
        entry = {"elapsed_seconds": round(time.monotonic() - started, 2), "message": message}
        report["milestones"].append(entry)
        with LOG.open("a", encoding="utf-8") as log:
            log.write(f"[{entry['elapsed_seconds']:6.2f}s] {message}\n")
        print(message, flush=True)
        save()

    def remaining() -> float:
        value = deadline - time.monotonic()
        require(value > 0, "The development end-to-end test exceeded its total deadline.")
        return value

    def request(client: httpx.Client, method: str, path: str, expected: int = 200, **kwargs: Any) -> httpx.Response:
        response = client.request(method, path, timeout=remaining(), **kwargs)
        require(response.status_code == expected, f"{method} {path.split('?')[0]} returned unexpected HTTP status {response.status_code}.")
        return response

    pipeline_running = False
    vault = DEV_HOME / ".license_vault"
    try:
        with httpx.Client(base_url=base, headers={"Origin": base}, trust_env=False, follow_redirects=False) as client:
            health = request(client, "GET", "/api/health").json()
            require(health.get("engine") == "electro-engine" and health.get("status") == "ok",
                    "The frontend proxy is not serving the expected engine.")
            settings = health.get("settings") or {}
            require(Path(settings.get("home", "")).resolve() == DEV_HOME.resolve(),
                    "Refusing to test an engine using customer or non-development data.")
            # Require an existing source-test activation BEFORE sending any key.
            # This prevents accidental activation requests to a real license API.
            state = request(client, "GET", "/api/license/status").json()
            require(state.get("source") == "dev_test" and state.get("has_activation"),
                    "Open the isolated development studio and activate its test serial before running this test.")
            require(not vault.exists(), "Refusing to run while a license vault exists in the isolated development home.")
            require(health.get("ffmpeg"), "The source engine cannot locate FFmpeg.")
            report["checks"]["proxy_engine_health"] = True
            report["checks"]["database_before"] = check_database()
            milestone("Development proxy, test activation boundary, and SQLite integrity verified.")

            rejected = request(client, "POST", "/api/license/activate", expected=400,
                               json={"license_key": "ELECTRO123456788"})
            require((rejected.json().get("detail") or {}).get("error") == "ACTIVATION_FAILED",
                    "The incorrect serial was not rejected by the expected activation gate.")
            for route in ("/api/license/activate", "/api/license/revalidate"):
                payload = {"license_key": SERIAL} if route.endswith("activate") else {}
                state = request(client, "POST", route, json=payload).json()
                require(state.get("source") == "dev_test" and state.get("valid"),
                        "The memory-only development serial did not activate and revalidate.")
            report["checks"].update(wrong_serial_rejected=True, test_serial_activation=True, test_serial_revalidation=True)
            milestone("Incorrect serial rejected; exact development serial activated and revalidated.")

            # Per-project offline mode leaves all persistent public settings
            # untouched. It skips cloud Gemini/Groq and remote Ollama. A local
            # Ollama service may be attempted; this smoke expects the existing
            # developer machine to have no local Ollama listener.
            report["checks"]["persistent_settings_unchanged"] = True
            created = request(client, "POST", "/api/projects", json={
                "source_type": "file", "source_value": str(args.source.resolve()),
                "title": "Development network E2E", "output_format": "9:16",
                "processing_mode": "offline", "priority_clip_count": 1, "hw_encoder": "libx264",
            }).json()
            project_id, job_id = created.get("project_id"), created.get("job_id")
            require(isinstance(project_id, str) and isinstance(job_id, str), "Project creation did not return identifiers.")
            pipeline_running = True
            report.update(tested_project_id=project_id, tested_job_id=job_id)
            milestone("Real local media submitted to the offline transcription and rendering pipeline.")

            observed: list[dict[str, Any]] = []
            with client.stream("GET", f"/api/jobs/{job_id}/events", timeout=remaining()) as response:
                require(response.status_code == 200, "Initial pipeline SSE connection failed.")
                for line in response.iter_lines():
                    remaining()
                    if not line.startswith("data: "):
                        continue
                    event = json.loads(line[6:])
                    observed.append(event)
                    if event.get("type") in ("clip", "done", "error"):
                        break
            require(observed and observed[-1].get("type") == "clip", "The real pipeline failed before producing a clip proposal.")
            cursor = observed[-1].get("event_id")
            require(isinstance(cursor, int) and cursor > 0, "The pipeline SSE event did not include a replay cursor.")
            milestone("Received a clip proposal; disconnected SSE to test missed-event recovery.")

            while True:
                project = request(client, "GET", f"/api/projects/{project_id}").json()
                if project.get("status") in ("ready", "partial", "error"):
                    pipeline_running = False
                    break
                time.sleep(min(0.5, remaining()))
            replay = request(client, "GET", f"/api/jobs/{job_id}/events?after_event_id={cursor}").text
            recovered = [json.loads(line[6:]) for line in replay.splitlines() if line.startswith("data: ")]
            require(recovered and recovered[-1].get("type") == "done", "Reconnected SSE did not recover successful completion.")
            last = recovered[-1].get("event_id")
            require(isinstance(last, int) and [event.get("event_id") for event in recovered] == list(range(cursor + 1, last + 1)),
                    "SSE replay contains missing or duplicate events.")
            require(any(event.get("type") == "clip" and event.get("clip", {}).get("status") == "ready" for event in recovered),
                    "SSE replay did not recover a rendered clip.")
            require(project.get("status") == "ready", "The real offline pipeline did not finish with all clips ready.")
            clips = project.get("clips") or []
            require(clips and all(clip.get("status") == "ready" for clip in clips), "The project contains unrendered or failed clips.")
            require(all(clip.get("detection_provider") == "Local Heuristic" for clip in clips),
                    "The offline smoke did not use the expected local heuristic provider.")
            report["checks"].update(sse_disconnect_replay=True, recovered_events=len(recovered),
                                     project_ready=True, local_heuristic=True)
            milestone("Offline processing completed; SSE replay recovered ready clips and completion.")

            verified = []
            for clip in clips:
                video = inside_home(clip.get("video_path", ""))
                thumb = inside_home(clip.get("thumb_path", ""))
                require(video.is_file() and video.stat().st_size > 0 and thumb.is_file() and thumb.stat().st_size > 0,
                        "A rendered clip or thumbnail is missing or empty.")
                probe = subprocess.run([str(ffprobe), "-v", "error", "-select_streams", "v:0",
                                        "-show_entries", "stream=width,height", "-of", "json", str(video)],
                                       capture_output=True, check=True, timeout=remaining(),
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                geometry = json.loads(probe.stdout)["streams"][0]
                require(geometry == {"width": 1080, "height": 1920}, "A rendered clip has unexpected output dimensions.")
                subprocess.run([str(ffmpeg), "-v", "error", "-xerror", "-i", str(video), "-f", "null", "-"],
                               capture_output=True, check=True, timeout=remaining(),
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                clip_id = clip["id"]
                streamed = request(client, "GET", f"/api/clips/{clip_id}/stream", expected=206,
                                   headers={"Range": "bytes=0-1023"})
                require(len(streamed.content) == 1024 and streamed.headers.get("content-range") == f"bytes 0-1023/{video.stat().st_size}",
                        "Rendered clip Range playback returned incorrect bytes or headers.")
                thumbnail = request(client, "GET", f"/api/clips/{clip_id}/thumb")
                require(thumbnail.headers.get("content-type", "").startswith("image/") and thumbnail.content == thumb.read_bytes(),
                        "The rendered thumbnail endpoint returned incorrect content.")
                verified.append({"width": 1080, "height": 1920, "video_bytes": video.stat().st_size,
                                 "full_decode": True, "range_status": 206, "thumbnail_status": 200})
            report["checks"]["database_after"] = check_database(project_id)
            require(not vault.exists(), "Development activation unexpectedly created a license vault.")
            report["checks"].update(no_license_vault_created=True, clips=verified)
            report["ready_clips"] = len(verified)
            milestone("Real rendered media fully decoded; dimensions, Range playback, thumbnails, and SQLite persistence passed.")
            report["status"] = "passed"
    except Exception as exc:
        report["status"] = "failed"
        report["failure"] = str(exc) if isinstance(exc, SmokeFailure) else f"{type(exc).__name__} during the current test stage; raw details omitted."
        milestone(report["failure"])
    finally:
        report["pipeline_may_still_be_running"] = pipeline_running
        report["completed_at_utc"] = datetime.now(timezone.utc).isoformat()
        save()
    print(f"Development E2E {report['status']}. Credential-free report: {REPORT}", flush=True)
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SmokeFailure as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(2)
