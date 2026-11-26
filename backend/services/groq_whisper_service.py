"""Official Groq Whisper client for ElectroShorts fast-cloud transcription.

Audio is normalized to 16 kHz mono and every upload is kept below Groq's
25 MB attachment limit. Large sources are compressed and, when necessary,
split into timestamp-adjusted chunks before their responses are merged.
"""
from __future__ import annotations

import concurrent.futures
import random
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

import config
from utils import ffmpeg_locator

ProgressCb = Optional[Callable[[str, float], None]]

GROQ_MODEL = "whisper-large-v3"
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
CHUNK_DURATION_SECONDS = 20 * 60
REQUEST_TIMEOUT_SECONDS = 300.0
MAX_RATE_LIMIT_RETRIES = 4
BACKOFF_BASE_SECONDS = 1.0
BACKOFF_MAX_SECONDS = 16.0
BACKOFF_JITTER_SECONDS = 0.5


class GroqWhisperError(RuntimeError):
    """Base error for Groq transcription failures."""


class GroqMissingApiKeyError(GroqWhisperError):
    """Raised when fast-cloud mode has no Groq credential."""


class GroqAuthenticationError(GroqWhisperError):
    """Raised when Groq rejects the configured credential."""


class GroqRateLimitError(GroqWhisperError):
    """Raised when Groq remains rate-limited after all retries."""


class GroqAudioTooLargeError(GroqWhisperError):
    """Raised when an audio chunk cannot be reduced below 25 MB."""


@dataclass(frozen=True)
class AudioChunk:
    path: Path
    offset: float
    duration: float


def _run_ffmpeg(arguments: Sequence[str], timeout: int = 900) -> None:
    command = [
        ffmpeg_locator.ffmpeg(),
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        *arguments,
    ]
    completed = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if completed.returncode != 0:
        detail = (completed.stderr or "Unknown FFmpeg error").strip()[:500]
        raise GroqWhisperError(f"Audio preparation failed: {detail}")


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
        raise GroqWhisperError(
            f"Could not determine media duration: {(completed.stderr or '').strip()[:300]}"
        )
    try:
        duration = float(completed.stdout.strip())
    except (TypeError, ValueError) as exc:
        raise GroqWhisperError("Could not determine media duration.") from exc
    if duration <= 0:
        raise GroqWhisperError("Media has no usable audio duration.")
    return duration


def _extract_audio(source: Path, destination: Path, *, mp3: bool = False) -> None:
    codec_args = ["-c:a", "libmp3lame", "-b:a", "48k"] if mp3 else ["-c:a", "flac"]
    _run_ffmpeg(
        [
            "-i",
            str(source),
            "-map",
            "0:a:0",
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            *codec_args,
            str(destination),
        ]
    )
    if not destination.is_file() or destination.stat().st_size == 0:
        raise GroqWhisperError("FFmpeg produced no usable audio file.")


def _render_chunk(
    source: Path,
    destination: Path,
    start: float,
    duration: float,
) -> None:
    _run_ffmpeg(
        [
            "-ss",
            f"{start:.3f}",
            "-i",
            str(source),
            "-t",
            f"{duration:.3f}",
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
    )


def _split_to_bounded_chunks(
    source: Path,
    work_dir: Path,
    total_duration: float,
) -> List[AudioChunk]:
    pending: List[Tuple[float, float]] = []
    start = 0.0
    while start < total_duration:
        duration = min(float(CHUNK_DURATION_SECONDS), total_duration - start)
        pending.append((start, duration))
        start += duration

    chunks: List[AudioChunk] = []
    next_index = 0
    while pending:
        offset, duration = pending.pop(0)
        chunk_path = work_dir / f"chunk-{next_index:04d}.mp3"
        next_index += 1
        _render_chunk(source, chunk_path, offset, duration)
        if chunk_path.stat().st_size <= MAX_UPLOAD_BYTES:
            chunks.append(AudioChunk(chunk_path, offset, duration))
            continue

        chunk_path.unlink(missing_ok=True)
        if duration <= 30.0:
            raise GroqAudioTooLargeError(
                "A compressed 30-second audio chunk still exceeds Groq's 25 MB limit."
            )
        first_duration = duration / 2.0
        pending.insert(0, (offset + first_duration, duration - first_duration))
        pending.insert(0, (offset, first_duration))

    return sorted(chunks, key=lambda item: item.offset)


def prepare_audio_chunks(media_path: str, work_dir: Path) -> Tuple[List[AudioChunk], float]:
    """Return upload-ready chunks, each guaranteed to be at most 25 MB."""
    source = Path(media_path)
    if not source.is_file():
        raise GroqWhisperError(f"Media file not found: {source}")

    total_duration = _probe_duration(source)
    flac_path = work_dir / "audio.flac"
    _extract_audio(source, flac_path)
    if flac_path.stat().st_size <= MAX_UPLOAD_BYTES:
        return [AudioChunk(flac_path, 0.0, total_duration)], total_duration

    compressed_path = work_dir / "audio-64k.mp3"
    _extract_audio(source, compressed_path, mp3=True)
    if compressed_path.stat().st_size <= MAX_UPLOAD_BYTES:
        return [AudioChunk(compressed_path, 0.0, total_duration)], total_duration

    return _split_to_bounded_chunks(source, work_dir, total_duration), total_duration


def _value(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(key, default)
    return getattr(item, key, default)


def _float_value(item: Any, key: str, default: float = 0.0) -> float:
    try:
        value = _value(item, key, default)
        return float(default if value is None else value)
    except (TypeError, ValueError):
        return default


def normalize_groq_response(response: Any) -> Dict[str, Any]:
    """Normalize an SDK response to ElectroShorts' transcript schema."""
    raw_segments = list(_value(response, "segments", []) or [])
    raw_words = list(_value(response, "words", []) or [])
    if not raw_words:
        for segment in raw_segments:
            raw_words.extend(list(_value(segment, "words", []) or []))

    words: List[Dict[str, Any]] = []
    for item in raw_words:
        token = str(_value(item, "word", "") or "").strip()
        if not token:
            continue
        words.append(
            {
                "word": token,
                "start": round(_float_value(item, "start"), 3),
                "end": round(_float_value(item, "end"), 3),
            }
        )

    segments: List[Dict[str, Any]] = []
    for item in raw_segments:
        text = str(_value(item, "text", "") or "").strip()
        if not text:
            continue
        segments.append(
            {
                "start": round(_float_value(item, "start"), 3),
                "end": round(_float_value(item, "end"), 3),
                "text": text,
            }
        )

    if not words:
        raise GroqWhisperError("Groq returned no word-level timestamps.")
    if not segments:
        raise GroqWhisperError("Groq returned no segment-level timestamps.")

    text = str(_value(response, "text", "") or "").strip()
    return {
        "language": str(_value(response, "language", "") or "en"),
        "duration": _float_value(response, "duration"),
        "model": GROQ_MODEL,
        "device": "groq-cloud",
        "provider": "Groq",
        "words": words,
        "segments": segments,
        "text": text or " ".join(segment["text"] for segment in segments),
    }


class GroqWhisperClient:
    """Small retrying wrapper around the official synchronous Groq client."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        *,
        client: Any = None,
        max_rate_limit_retries: int = MAX_RATE_LIMIT_RETRIES,
        sleep_fn: Callable[[float], None] = time.sleep,
        jitter_fn: Callable[[float, float], float] = random.uniform,
    ) -> None:
        resolved_key = (api_key or config.get_setting("groq_api_key") or "").strip()
        if not resolved_key:
            raise GroqMissingApiKeyError(
                "Groq API key is not configured. Add it in Settings or set GROQ_API_KEY."
            )

        self._api_key = resolved_key
        try:
            import groq
            from groq import Groq
            self._groq = groq
            self._client = client or Groq(
                api_key=resolved_key,
                timeout=REQUEST_TIMEOUT_SECONDS,
                max_retries=0,
            )
        except ImportError:
            self._groq = None
            self._client = client

        self._max_rate_limit_retries = max(0, int(max_rate_limit_retries))
        self._sleep = sleep_fn
        self._jitter = jitter_fn

    @staticmethod
    def _status_code(error: Exception) -> Optional[int]:
        try:
            return int(getattr(error, "status_code", 0)) or None
        except (TypeError, ValueError):
            return None

    def _transcribe_file_httpx(
        self,
        audio_path: Path,
        *,
        language: Optional[str] = None,
        progress_cb: ProgressCb = None,
    ) -> Dict[str, Any]:
        import httpx

        files = {"file": (audio_path.name, audio_path.read_bytes(), "audio/mpeg")}
        data: Dict[str, Any] = {
            "model": GROQ_MODEL,
            "response_format": "verbose_json",
            "timestamp_granularities[]": ["word", "segment"],
            "temperature": "0.0",
        }
        if language:
            data["language"] = language

        for attempt in range(self._max_rate_limit_retries + 1):
            try:
                response = httpx.post(
                    "https://api.groq.com/openai/v1/audio/transcriptions",
                    headers={"Authorization": f"Bearer {self._api_key}"},
                    files=files,
                    data=data,
                    timeout=REQUEST_TIMEOUT_SECONDS,
                )
            except httpx.HTTPError as exc:
                if attempt >= self._max_rate_limit_retries:
                    raise GroqWhisperError(f"Groq HTTP request failed: {exc}") from exc
                delay = min(BACKOFF_MAX_SECONDS, BACKOFF_BASE_SECONDS * (2 ** attempt)) + self._jitter(0.0, BACKOFF_JITTER_SECONDS)
                if progress_cb:
                    progress_cb(f"Groq network retry in {delay:.1f}s ({attempt + 1}/{self._max_rate_limit_retries})", 0.2)
                self._sleep(delay)
                continue

            if response.status_code == 200:
                try:
                    return normalize_groq_response(response.json())
                except Exception as exc:
                    raise GroqWhisperError(f"Groq returned unparseable transcript JSON: {exc}") from exc
            if response.status_code in (401, 403):
                raise GroqAuthenticationError("Groq rejected the configured API key. Check or replace it in Settings.")
            if response.status_code == 413:
                raise GroqAudioTooLargeError("Groq rejected the audio as larger than its 25 MB attachment limit.")
            if response.status_code == 429:
                if attempt >= self._max_rate_limit_retries:
                    raise GroqRateLimitError("Groq remained rate-limited after exponential-backoff retries.")
                delay = min(BACKOFF_MAX_SECONDS, BACKOFF_BASE_SECONDS * (2 ** attempt)) + self._jitter(0.0, BACKOFF_JITTER_SECONDS)
                if progress_cb:
                    progress_cb(f"Groq rate limit; retrying in {delay:.1f}s ({attempt + 1}/{self._max_rate_limit_retries})", 0.2)
                self._sleep(delay)
                continue
            raise GroqWhisperError(f"Groq HTTP error {response.status_code}: {response.text[:300]}")

        raise GroqRateLimitError("Groq rate-limit retries were exhausted.")

    def transcribe_file(
        self,
        audio_path: Path,
        *,
        language: Optional[str] = None,
        progress_cb: ProgressCb = None,
    ) -> Dict[str, Any]:
        size = audio_path.stat().st_size
        if size > MAX_UPLOAD_BYTES:
            raise GroqAudioTooLargeError(
                f"Audio upload is {size / 1024 / 1024:.1f} MB; Groq accepts at most 25 MB."
            )

        if self._client is None:
            return self._transcribe_file_httpx(audio_path, language=language, progress_cb=progress_cb)

        request: Dict[str, Any] = {
            "file": (audio_path.name, audio_path.read_bytes()),
            "model": GROQ_MODEL,
            "response_format": "verbose_json",
            "timestamp_granularities": ["word", "segment"],
            "temperature": 0.0,
        }
        if language:
            request["language"] = language

        for attempt in range(self._max_rate_limit_retries + 1):
            try:
                response = self._client.audio.transcriptions.create(**request)
                return normalize_groq_response(response)
            except Exception as exc:  # SDK exceptions are handled by type/status below.
                status = self._status_code(exc)
                if isinstance(exc, getattr(self._groq, "AuthenticationError", ())):
                    raise GroqAuthenticationError(
                        "Groq rejected the configured API key. Check or replace it in Settings."
                    ) from exc
                if status in (401, 403):
                    raise GroqAuthenticationError(
                        "Groq rejected the configured API key. Check or replace it in Settings."
                    ) from exc
                if status == 413:
                    raise GroqAudioTooLargeError(
                        "Groq rejected the audio as larger than its 25 MB attachment limit."
                    ) from exc

                is_rate_limit = status == 429 or isinstance(
                    exc, getattr(self._groq, "RateLimitError", ())
                )
                if is_rate_limit:
                    if attempt >= self._max_rate_limit_retries:
                        raise GroqRateLimitError(
                            "Groq remained rate-limited after exponential-backoff retries."
                        ) from exc
                    delay = min(
                        BACKOFF_MAX_SECONDS,
                        BACKOFF_BASE_SECONDS * (2 ** attempt),
                    ) + self._jitter(0.0, BACKOFF_JITTER_SECONDS)
                    if progress_cb:
                        progress_cb(
                            f"Groq rate limit; retrying in {delay:.1f}s "
                            f"({attempt + 1}/{self._max_rate_limit_retries})",
                            0.2,
                        )
                    self._sleep(delay)
                    continue

                message = str(exc).strip() or type(exc).__name__
                raise GroqWhisperError(f"Groq transcription request failed: {message}") from exc

        raise GroqRateLimitError("Groq rate-limit retries were exhausted.")


def _offset_transcript(transcript: Dict[str, Any], offset: float) -> Dict[str, Any]:
    if not offset:
        return transcript
    transcript = dict(transcript)
    transcript["words"] = [
        {
            **word,
            "start": round(float(word["start"]) + offset, 3),
            "end": round(float(word["end"]) + offset, 3),
        }
        for word in transcript["words"]
    ]
    transcript["segments"] = [
        {
            **segment,
            "start": round(float(segment["start"]) + offset, 3),
            "end": round(float(segment["end"]) + offset, 3),
        }
        for segment in transcript["segments"]
    ]
    return transcript


def transcribe(
    media_path: str,
    progress_cb: ProgressCb = None,
    language: Optional[str] = None,
) -> Dict[str, Any]:
    """Transcribe media with Groq and return ElectroShorts' standard schema."""
    config.ensure_dirs()
    if progress_cb:
        progress_cb("Preparing audio for Groq", 0.03)

    client = GroqWhisperClient()
    with tempfile.TemporaryDirectory(prefix="groq-whisper-", dir=str(config.WORK_DIR)) as folder:
        chunks, total_duration = prepare_audio_chunks(media_path, Path(folder))
        merged_words: List[Dict[str, Any]] = []
        merged_segments: List[Dict[str, Any]] = []
        text_parts: List[str] = []
        language_result = language or ""

        chunk_count = len(chunks)
        if chunk_count == 1:
            if progress_cb:
                progress_cb("Transcribing with Groq (1/1)", 0.2)
            results = [
                _offset_transcript(
                    client.transcribe_file(
                        chunks[0].path,
                        language=language,
                        progress_cb=progress_cb,
                    ),
                    chunks[0].offset,
                )
            ]
        else:
            completed_chunks = 0
            progress_lock = threading.Lock()
            ordered_results: List[Optional[Dict[str, Any]]] = [None] * chunk_count

            def _transcribe_one(idx: int, item: AudioChunk) -> None:
                nonlocal completed_chunks
                res = _offset_transcript(
                    client.transcribe_file(
                        item.path,
                        language=language,
                        progress_cb=progress_cb,
                    ),
                    item.offset,
                )
                ordered_results[idx] = res
                if progress_cb:
                    with progress_lock:
                        completed_chunks += 1
                        progress_cb(
                            f"Transcribing with Groq ({completed_chunks}/{chunk_count})",
                            0.1 + (completed_chunks / chunk_count) * 0.8,
                        )

            workers = min(4, chunk_count)
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
                futures = [
                    executor.submit(_transcribe_one, index, chunk)
                    for index, chunk in enumerate(chunks)
                ]
                for fut in futures:
                    fut.result()
            results = [item for item in ordered_results if item is not None]

        for normalized in results:
            merged_words.extend(normalized["words"])
            merged_segments.extend(normalized["segments"])
            if normalized.get("text"):
                text_parts.append(str(normalized["text"]).strip())
            language_result = language_result or normalized.get("language", "")

        if not merged_words or not merged_segments:
            raise GroqWhisperError("Groq returned an empty transcription.")
        if progress_cb:
            progress_cb("Groq transcription complete", 1.0)
        return {
            "language": language_result or "en",
            "duration": total_duration,
            "model": GROQ_MODEL,
            "device": "groq-cloud",
            "provider": "Groq",
            "words": merged_words,
            "segments": merged_segments,
            "text": " ".join(part for part in text_parts if part).strip(),
        }
