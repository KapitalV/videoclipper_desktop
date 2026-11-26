"""AssemblyAI cloud transcription backup service for ElectroShorts.

Uploads compressed 16 kHz mono MP3 audio to AssemblyAI's v2 REST API,
polls until completion, and normalizes word-level timestamps (ms -> s)
and sentence segments to ElectroShorts' standard transcript schema.
"""
from __future__ import annotations

import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional

import httpx

import config
from utils import ffmpeg_locator

ProgressCb = Optional[Callable[[str, float], None]]

BASE_URL = "https://api.assemblyai.com/v2"
UPLOAD_TIMEOUT_SECONDS = 180.0
REQUEST_TIMEOUT_SECONDS = 60.0
POLL_TIMEOUT_SECONDS = 600.0


class AssemblyAIError(RuntimeError):
    """Base error for AssemblyAI transcription failures."""


class AssemblyAIMissingApiKeyError(AssemblyAIError):
    """Raised when AssemblyAI fallback has no configured API key."""


class AssemblyAIAuthenticationError(AssemblyAIError):
    """Raised when AssemblyAI rejects the configured API key."""


def _extract_audio_mp3(source: Path, destination: Path) -> None:
    command = [
        ffmpeg_locator.ffmpeg(),
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(source),
        "-map",
        "0:a:0",
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "libmp3lame",
        "-b:a",
        "48k",
        str(destination),
    ]
    completed = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=600,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if completed.returncode != 0 or not destination.is_file() or destination.stat().st_size == 0:
        detail = (completed.stderr or "Unknown FFmpeg error").strip()[:400]
        raise AssemblyAIError(f"Audio extraction failed: {detail}")


def _probe_duration(media_path: Path) -> float:
    completed = subprocess.run(
        [
            ffmpeg_locator.ffprobe(),
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(media_path),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if completed.returncode != 0:
        return 0.0
    try:
        return max(0.0, float((completed.stdout or "").strip()))
    except (TypeError, ValueError):
        return 0.0


def normalize_assemblyai_response(
    payload: Mapping[str, Any],
    duration: float = 0.0,
) -> Dict[str, Any]:
    """Normalize an AssemblyAI /v2/transcript payload to ElectroShorts' schema."""
    raw_words = list(payload.get("words") or [])
    words: List[Dict[str, Any]] = []
    for item in raw_words:
        if not isinstance(item, Mapping):
            continue
        token = str(item.get("text") or "").strip()
        if not token:
            continue
        start_s = round(max(0.0, float(item.get("start") or 0.0)) / 1000.0, 3)
        end_s = round(max(start_s + 0.02, float(item.get("end") or 0.0) / 1000.0), 3)
        entry: Dict[str, Any] = {"word": token, "start": start_s, "end": end_s}
        if item.get("confidence") is not None:
            entry["probability"] = round(float(item["confidence"]), 3)
        words.append(entry)

    full_text = str(payload.get("text") or "").strip()
    audio_duration = float(payload.get("audio_duration") or duration or 0.0)
    if not words and full_text and audio_duration > 0:
        tokens = full_text.split()
        step = audio_duration / max(1, len(tokens))
        for idx, token in enumerate(tokens):
            w_start = round(idx * step, 3)
            w_end = round(max(w_start + 0.02, min(audio_duration, (idx + 1) * step)), 3)
            words.append({"word": token, "start": w_start, "end": w_end})

    if not words:
        raise AssemblyAIError("Assembly AI returned no word timestamps.")

    segments: List[Dict[str, Any]] = []
    bucket: List[Dict[str, Any]] = []
    for pos, word in enumerate(words):
        bucket.append(word)
        token = str(word["word"])
        gap = (words[pos + 1]["start"] - word["end"]) if pos + 1 < len(words) else 0.0
        span = word["end"] - bucket[0]["start"]
        if (
            token.endswith((".", "!", "?", "।"))
            or gap > 0.85
            or len(bucket) >= 18
            or span >= 8.0
        ):
            segments.append(
                {
                    "start": bucket[0]["start"],
                    "end": bucket[-1]["end"],
                    "text": " ".join(w["word"] for w in bucket),
                }
            )
            bucket = []
    if bucket:
        segments.append(
            {
                "start": bucket[0]["start"],
                "end": bucket[-1]["end"],
                "text": " ".join(w["word"] for w in bucket),
            }
        )

    final_duration = audio_duration or (words[-1]["end"] if words else 0.0)
    return {
        "language": str(payload.get("language_code") or "en").strip() or "en",
        "duration": round(final_duration, 3),
        "model": str(payload.get("speech_model_used") or "assemblyai-universal"),
        "device": "assemblyai-cloud",
        "provider": "Assembly AI",
        "words": words,
        "segments": segments,
        "text": full_text or " ".join(seg["text"] for seg in segments),
    }


def transcribe(
    media_path: str,
    progress_cb: ProgressCb = None,
    *,
    api_key: Optional[str] = None,
    language: Optional[str] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Dict[str, Any]:
    """Upload compressed audio and transcribe via AssemblyAI v2."""
    resolved_key = (api_key or config.get_setting("assemblyai_api_key") or "").strip()
    if not resolved_key:
        raise AssemblyAIMissingApiKeyError(
            "Assembly AI key is not configured. Add it in Settings."
        )

    source = Path(media_path)
    if not source.is_file():
        raise AssemblyAIError(f"Media file not found: {source}")

    config.ensure_dirs()
    duration = _probe_duration(source)
    if progress_cb:
        progress_cb("Transcription through Assembly AI: preparing audio", 0.08)

    with tempfile.TemporaryDirectory(prefix="assemblyai-", dir=str(config.WORK_DIR)) as folder:
        mp3_path = Path(folder) / "audio-48k.mp3"
        _extract_audio_mp3(source, mp3_path)

        headers = {"Authorization": resolved_key}
        if progress_cb:
            progress_cb("Transcription through Assembly AI: uploading audio", 0.2)

        try:
            upload_res = httpx.post(
                f"{BASE_URL}/upload",
                headers={**headers, "Content-Type": "application/octet-stream"},
                content=mp3_path.read_bytes(),
                timeout=UPLOAD_TIMEOUT_SECONDS,
            )
        except httpx.HTTPError as exc:
            raise AssemblyAIError(f"Assembly AI audio upload failed: {exc}") from exc

        if upload_res.status_code in (401, 403):
            raise AssemblyAIAuthenticationError(
                "Assembly AI rejected the configured key. Update it in Settings and restart."
            )
        if upload_res.status_code >= 400:
            raise AssemblyAIError(
                f"Assembly AI upload error HTTP {upload_res.status_code}: {upload_res.text[:250]}"
            )
        upload_url = (upload_res.json() or {}).get("upload_url")
        if not upload_url:
            raise AssemblyAIError("Assembly AI did not return an upload URL.")

        payload: Dict[str, Any] = {"audio_url": upload_url}
        if language:
            payload["language_code"] = language
        else:
            payload["language_detection"] = True

        if progress_cb:
            progress_cb("Transcription through Assembly AI: processing speech", 0.38)

        try:
            submit_res = httpx.post(
                f"{BASE_URL}/transcript",
                headers={**headers, "Content-Type": "application/json"},
                json=payload,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except httpx.HTTPError as exc:
            raise AssemblyAIError(f"Assembly AI submit request failed: {exc}") from exc

        if submit_res.status_code in (401, 403):
            raise AssemblyAIAuthenticationError(
                "Assembly AI rejected the configured key. Update it in Settings and restart."
            )
        if submit_res.status_code >= 400:
            raise AssemblyAIError(
                f"Assembly AI submit error HTTP {submit_res.status_code}: {submit_res.text[:250]}"
            )
        transcript_id = (submit_res.json() or {}).get("id")
        if not transcript_id:
            raise AssemblyAIError("Assembly AI returned no transcript ID.")

        poll_url = f"{BASE_URL}/transcript/{transcript_id}"
        deadline = time.monotonic() + POLL_TIMEOUT_SECONDS
        interval = 1.5
        step = 0
        while time.monotonic() < deadline:
            sleep_fn(interval)
            interval = min(3.0, interval + 0.5)
            step += 1
            try:
                poll_res = httpx.get(poll_url, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS)
            except httpx.HTTPError as exc:
                raise AssemblyAIError(f"Assembly AI polling failed: {exc}") from exc

            if poll_res.status_code in (401, 403):
                raise AssemblyAIAuthenticationError(
                    "Assembly AI rejected the configured key."
                )
            if poll_res.status_code >= 400:
                raise AssemblyAIError(
                    f"Assembly AI poll HTTP {poll_res.status_code}: {poll_res.text[:250]}"
                )
            body = poll_res.json() or {}
            status = str(body.get("status") or "").lower()
            if status == "completed":
                if progress_cb:
                    progress_cb("Transcription through Assembly AI complete", 1.0)
                return normalize_assemblyai_response(body, duration=duration)
            if status == "error":
                raise AssemblyAIError(
                    f"Assembly AI failed: {body.get('error') or 'unknown error'}"
                )
            if progress_cb:
                progress_cb(
                    "Transcription through Assembly AI: analyzing speech",
                    min(0.92, 0.4 + step * 0.05),
                )

        raise AssemblyAIError("Assembly AI transcription timed out.")
