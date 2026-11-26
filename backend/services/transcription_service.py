"""Unified Groq/local audio transcription service (Module 2).

Produces full text plus exact word-level timestamps. Every provider returns
``word``, ``start`` and ``end``; local faster-whisper also supplies the
optional ``probability`` field.

Model selection: base/small on CPU, large-v3-turbo when CUDA is detected,
override with the `whisper_model` setting or ELECTRO_WHISPER_MODEL env.
"""
from __future__ import annotations

import base64
import concurrent.futures
import json
import os
import re
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Callable, Dict, List, Optional

import config
from utils import ffmpeg_locator

_GEMINI_TRANSCRIPTION_MODELS = ("gemini-3.5-flash-lite", "gemini-flash-latest", "gemini-3.6-flash")
_GEMINI_INLINE_MAX_BYTES = 12 * 1024 * 1024
_GEMINI_CHUNK_SECONDS = 15 * 60

_model_cache: Dict[str, object] = {}
_model_lock = threading.Lock()

CPU_MODELS = ("base", "small")
CUDA_MODEL = "large-v3-turbo"

ProgressCb = Optional[Callable[[str, float], None]]


class TranscriptionError(RuntimeError):
    pass


def _detect_cuda() -> bool:
    try:
        import ctranslate2

        return ctranslate2.get_cuda_device_count() > 0
    except Exception:
        return False


def resolve_model_size() -> str:
    override = os.environ.get("ELECTRO_WHISPER_MODEL") or config.get_setting("whisper_model", "auto")
    if override and override != "auto":
        return override
    return CUDA_MODEL if _detect_cuda() else "small"


def _get_model(model_size: str):
    from faster_whisper import WhisperModel

    key = model_size
    with _model_lock:
        model = _model_cache.get(key)
        if model is None:
            device = "cuda" if _detect_cuda() else "cpu"
            compute_type = "float16" if device == "cuda" else "int8"
            model = WhisperModel(
                model_size,
                device=device,
                compute_type=compute_type,
                download_root=str(config.CACHE_DIR / "whisper"),
            )
            _model_cache[key] = model
        return model


def extract_audio(video_path: str, sample_rate: int = 16000) -> str:
    """Mono WAV for Whisper, extracted with the bundled ffmpeg."""
    config.ensure_dirs()
    fd, out_path = tempfile.mkstemp(suffix=".wav", dir=str(config.WORK_DIR))
    os.close(fd)
    command = [
        ffmpeg_locator.ffmpeg(),
        "-hide_banner", "-loglevel", "error", "-y",
        "-i", video_path,
        "-vn",
        "-ac", "1",
        "-ar", str(sample_rate),
        "-c:a", "pcm_s16le",
        out_path,
    ]
    completed = subprocess.run(
        command, capture_output=True, text=True, timeout=600,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if completed.returncode != 0 or not Path(out_path).exists():
        raise TranscriptionError(f"Audio extraction failed: {completed.stderr.strip()[:500]}")
    return out_path


def probe_duration(video_path: str) -> float:
    """Media duration in seconds via bundled ffprobe."""
    command = [
        ffmpeg_locator.ffprobe(),
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "json",
        video_path,
    ]
    completed = subprocess.run(
        command, capture_output=True, text=True, timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if completed.returncode != 0:
        raise TranscriptionError(f"ffprobe failed: {completed.stderr.strip()[:300]}")
    metadata = json.loads(completed.stdout or "{}")
    try:
        return float(metadata["format"]["duration"])
    except (KeyError, ValueError) as exc:
        raise TranscriptionError("Could not determine media duration.") from exc


def _transcribe_local(
    video_path: str,
    progress_cb: ProgressCb = None,
    model_size: Optional[str] = None,
) -> Dict:
    """Transcribe locally and return a serialisable transcript payload.

    Returns:
        {
          "language": "en",
          "duration": float,
          "model": "small",
          "device": "cpu"|"cuda",
          "words": [{"word","start","end","probability"}, ...],
          "segments": [{"start","end","text"}, ...],
          "text": str,
        }
    """
    from faster_whisper import WhisperModel  # noqa: F401  (import check)

    model_size = model_size or resolve_model_size()
    device = "cuda" if _detect_cuda() else "cpu"
    if progress_cb:
        progress_cb(f"Loading Whisper '{model_size}' on {device}", 0.05)

    wav_path = extract_audio(video_path)
    try:
        model = _get_model(model_size)
        if progress_cb:
            progress_cb("Transcribing audio", 0.15)

        segments_iter, info = model.transcribe(
            wav_path,
            beam_size=5,
            word_timestamps=True,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 350},
        )

        words: List[Dict] = []
        segments: List[Dict] = []
        text_parts: List[str] = []
        total = float(info.duration or probe_duration(video_path) or 0.0)

        for seg in segments_iter:
            seg_text = (seg.text or "").strip()
            if seg_text:
                segments.append({"start": round(seg.start, 3), "end": round(seg.end, 3), "text": seg_text})
                text_parts.append(seg_text)
            for word in seg.words or []:
                token = (word.word or "").strip()
                if not token:
                    continue
                words.append(
                    {
                        "word": token,
                        "start": round(float(word.start), 3),
                        "end": round(float(word.end), 3),
                        "probability": round(float(word.probability), 3),
                    }
                )
            if progress_cb and total > 0:
                progress_cb("Transcribing audio", min(0.95, 0.15 + (seg.end / total) * 0.8))

        if not words:
            raise TranscriptionError(
                "No speech detected in this media file. Try a different source or check the audio track."
            )

        return {
            "language": getattr(info, "language", "") or "en",
            "duration": total,
            "model": model_size,
            "device": device,
            "provider": "Local Whisper",
            "words": words,
            "segments": segments,
            "text": " ".join(text_parts),
        }
    finally:
        try:
            os.unlink(wav_path)
        except OSError:
            pass


def _transcribe_gemini_chunk(
    audio_path: Path,
    api_key: str,
    offset: float = 0.0,
) -> Dict:
    import httpx

    b64_data = base64.b64encode(audio_path.read_bytes()).decode("ascii")
    prompt = (
        "Transcribe the spoken audio accurately in its original language with sentence-level timestamps. "
        'Return ONLY valid JSON with shape: {"language": "<ISO-639-1 code>", '
        '"segments": [{"start": float, "end": float, "text": str}]}. '
        "Times must be seconds from the start of this audio file."
    )
    payload = {
        "contents": [
            {
                "parts": [
                    {"inline_data": {"mime_type": "audio/mp3", "data": b64_data}},
                    {"text": prompt},
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
            "maxOutputTokens": 8192,
        },
    }
    last_error: Optional[Exception] = None
    response = None
    for model_name in _GEMINI_TRANSCRIPTION_MODELS:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
        try:
            res = httpx.post(
                url,
                headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                json=payload,
                timeout=90.0,
            )
        except httpx.HTTPError as exc:
            last_error = exc
            continue
        if res.status_code == 200:
            response = res
            break
        if res.status_code in (404, 429, 503):
            last_error = TranscriptionError(f"Gemini {model_name} HTTP {res.status_code}")
            continue
        raise TranscriptionError(f"Gemini audio error HTTP {res.status_code}: {res.text[:250]}")

    if response is None:
        raise TranscriptionError(f"All Gemini models failed: {last_error}")

    raw_text = response.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
    if raw_text.startswith("```"):
        raw_text = re.sub(r"^```[a-zA-Z0-9_]*\s*", "", raw_text)
        raw_text = re.sub(r"\s*```$", "", raw_text).strip()
    parsed = json.loads(raw_text)
    raw_segments = parsed.get("segments") or []
    segments: List[Dict] = []
    words: List[Dict] = []
    for seg in raw_segments:
        text = str(seg.get("text") or "").strip()
        if not text:
            continue
        seg_start = max(0.0, float(seg.get("start") or 0.0)) + offset
        seg_end = max(seg_start + 0.1, float(seg.get("end") or seg_start + 1.0) + offset)
        segments.append({"start": round(seg_start, 3), "end": round(seg_end, 3), "text": text})
        tokens = text.split()
        step = (seg_end - seg_start) / max(1, len(tokens))
        for idx, token in enumerate(tokens):
            w_start = seg_start + idx * step
            w_end = min(seg_end, w_start + step)
            words.append(
                {
                    "word": token,
                    "start": round(w_start, 3),
                    "end": round(max(w_start + 0.02, w_end), 3),
                }
            )
    return {
        "language": str(parsed.get("language") or "en").strip() or "en",
        "segments": segments,
        "words": words,
        "text": " ".join(s["text"] for s in segments),
    }


def _transcribe_gemini_fast(video_path: str, progress_cb: ProgressCb = None) -> Dict:
    """Fast, free-tier Google Gemini cloud audio transcription."""
    api_key = (config.get_setting("gemini_api_key") or "").strip()
    if not api_key:
        raise TranscriptionError("No Gemini API key configured.")
    config.ensure_dirs()
    if progress_cb:
        progress_cb("Preparing compressed audio for Gemini cloud", 0.05)

    total_duration = probe_duration(video_path)
    with tempfile.TemporaryDirectory(prefix="gemini-transcribe-", dir=str(config.WORK_DIR)) as folder:
        work = Path(folder)
        mp3_path = work / "audio-32k.mp3"
        cmd = [
            ffmpeg_locator.ffmpeg(),
            "-hide_banner", "-loglevel", "error", "-y",
            "-i", video_path,
            "-vn", "-ac", "1", "-ar", "16000",
            "-c:a", "libmp3lame", "-b:a", "32k",
            str(mp3_path),
        ]
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=600,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if done.returncode != 0 or not mp3_path.is_file():
            raise TranscriptionError(f"Gemini audio extraction failed: {done.stderr.strip()[:300]}")

        chunks: List[tuple[Path, float]] = []
        if mp3_path.stat().st_size <= _GEMINI_INLINE_MAX_BYTES:
            chunks.append((mp3_path, 0.0))
        else:
            offset = 0.0
            idx = 0
            while offset < total_duration:
                part = work / f"part-{idx:03d}.mp3"
                chunk_dur = min(float(_GEMINI_CHUNK_SECONDS), total_duration - offset)
                subprocess.run(
                    [
                        ffmpeg_locator.ffmpeg(),
                        "-hide_banner", "-loglevel", "error", "-y",
                        "-ss", f"{offset:.3f}", "-i", str(mp3_path), "-t", f"{chunk_dur:.3f}",
                        "-c", "copy", str(part),
                    ],
                    capture_output=True, text=True, timeout=300,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    check=True,
                )
                chunks.append((part, offset))
                offset += chunk_dur
                idx += 1

        if progress_cb:
            progress_cb(f"Transcribing audio with Gemini ({len(chunks)} chunk(s))", 0.3)

        ordered: List[Optional[Dict]] = [None] * len(chunks)
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(3, len(chunks))) as pool:
            futs = {
                pool.submit(_transcribe_gemini_chunk, path, api_key, off): i
                for i, (path, off) in enumerate(chunks)
            }
            for fut, idx in futs.items():
                ordered[idx] = fut.result()

        merged_segments: List[Dict] = []
        merged_words: List[Dict] = []
        language = "en"
        for item in ordered:
            if not item:
                continue
            language = item["language"] or language
            merged_segments.extend(item["segments"])
            merged_words.extend(item["words"])

        if not merged_words or not merged_segments:
            raise TranscriptionError("Gemini returned an empty transcription.")

        if progress_cb:
            progress_cb("Transcription through Gemini complete", 1.0)
        return {
            "language": language,
            "duration": total_duration,
            "model": _GEMINI_TRANSCRIPTION_MODELS[0],
            "device": "gemini-cloud",
            "provider": "Gemini",
            "words": merged_words,
            "segments": merged_segments,
            "text": " ".join(s["text"] for s in merged_segments),
        }


def _verify_transcript_schema(transcript: Dict, provider: str) -> None:
    """Fail early if a provider response cannot feed highlights/subtitles."""
    if not isinstance(transcript, dict):
        raise TranscriptionError(f"{provider} returned a non-object transcript.")

    words = transcript.get("words")
    segments = transcript.get("segments")
    if not isinstance(words, list) or not words:
        raise TranscriptionError(f"{provider} returned no word timestamps.")
    if not isinstance(segments, list) or not segments:
        raise TranscriptionError(f"{provider} returned no segment timestamps.")

    for index, word in enumerate(words):
        if not isinstance(word, dict) or not all(key in word for key in ("word", "start", "end")):
            raise TranscriptionError(f"{provider} word {index} does not match the transcription schema.")
        try:
            float(word["start"])
            float(word["end"])
        except (TypeError, ValueError) as exc:
            raise TranscriptionError(f"{provider} word {index} has invalid timestamps.") from exc

    for index, segment in enumerate(segments):
        if not isinstance(segment, dict) or not all(
            key in segment for key in ("start", "end", "text")
        ):
            raise TranscriptionError(
                f"{provider} segment {index} does not match the transcription schema."
            )
        try:
            float(segment["start"])
            float(segment["end"])
        except (TypeError, ValueError) as exc:
            raise TranscriptionError(f"{provider} segment {index} has invalid timestamps.") from exc


def _selected_processing_mode(processing_mode: Optional[str]) -> str:
    selected = processing_mode or config.get_setting("processing_mode", "offline")
    normalized = str(selected or "offline").strip().lower()
    if normalized not in {"offline", "fast_cloud"}:
        raise TranscriptionError(
            f"Unsupported processing mode '{selected}'. Choose 'offline' or 'fast_cloud'."
        )
    return normalized


def transcribe(
    video_path: str,
    progress_cb: ProgressCb = None,
    model_size: Optional[str] = None,
    processing_mode: Optional[str] = None,
    fallback_to_local: bool = True,
) -> Dict:
    """Route transcription across Groq -> Gemini -> Assembly AI -> local Whisper.

    In ``fast_cloud`` mode, providers are tried strictly in order:
    Groq -> Gemini -> Assembly AI -> local Whisper (when ``fallback_to_local=True``).
    Progress messages carry the active platform name only (no API keys).
    """
    mode = _selected_processing_mode(processing_mode)
    cloud_errors: List[str] = []

    if mode == "fast_cloud":
        from services import assemblyai_service, groq_whisper_service

        def _try_groq() -> Dict:
            return groq_whisper_service.transcribe(video_path, progress_cb=progress_cb)

        def _try_gemini() -> Dict:
            if not (config.get_setting("gemini_api_key") or "").strip():
                raise TranscriptionError("No Gemini key configured.")
            return _transcribe_gemini_fast(video_path, progress_cb=progress_cb)

        def _try_assemblyai() -> Dict:
            return assemblyai_service.transcribe(video_path, progress_cb=progress_cb)

        cloud_chain = (
            ("Groq", _try_groq, True),
            ("Gemini", _try_gemini, bool((config.get_setting("gemini_api_key") or "").strip())),
            ("Assembly AI", _try_assemblyai, bool((config.get_setting("assemblyai_api_key") or "").strip())),
        )

        for provider_name, runner, enabled in cloud_chain:
            if not enabled:
                continue
            if progress_cb:
                progress_cb(f"Transcription through {provider_name}", 0.02)
            try:
                transcript = runner()
                _verify_transcript_schema(transcript, provider_name)
                if not transcript.get("provider"):
                    transcript = {**transcript, "provider": provider_name}
                return transcript
            except Exception as exc:
                err_msg = str(exc).strip() or type(exc).__name__
                cloud_errors.append(f"{provider_name}: {err_msg}")
                if not fallback_to_local:
                    raise TranscriptionError(
                        f"{provider_name} transcription failed: {err_msg}"
                    ) from exc
                if progress_cb:
                    progress_cb(
                        f"{provider_name} transcription failed ({err_msg}). Trying backup provider.",
                        0.04,
                    )

        if progress_cb:
            progress_cb(
                "Transcription through Local Whisper: Falling back to local Whisper.",
                0.05,
            )
    elif progress_cb:
        progress_cb("Transcription through Local Whisper", 0.02)

    try:
        transcript = _transcribe_local(
            video_path,
            progress_cb=progress_cb,
            model_size=model_size,
        )
        _verify_transcript_schema(transcript, "Local Whisper")
        if not transcript.get("provider"):
            transcript = {**transcript, "provider": "Local Whisper"}
    except TranscriptionError as exc:
        if cloud_errors:
            joined = " | ".join(cloud_errors)
            raise TranscriptionError(
                f"Cloud transcription failed ({joined}); local Whisper also failed: {exc}"
            ) from exc
        raise

    if cloud_errors:
        transcript = dict(transcript)
        transcript["warnings"] = [f"Cloud fallback: {' | '.join(cloud_errors)}"]
    return transcript
