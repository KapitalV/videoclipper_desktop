"""Multilingual dubbing engine (Module 6).

1. Speaker diarization — pyannote.audio when an HF token + install are present,
   otherwise a pause-based turn detector that clusters consecutive Whisper
   segments into speaker turns.
2. Syllabic translation — Gemini 3.6 Flash translates every turn while
   preserving the original syllable count within a ±10 % margin so the dub
   still fits the on-screen mouth movement.
3. Speech synthesis — ElevenLabs Multilingual v2 renders each translated turn,
   optionally through a cloned voice, positioned at the original timestamps.
4. Mixdown — FFmpeg ducks the original bed to the configured level
   (default -16 dB) and overlays the dub at 0 dB, then muxes onto video.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

import config
from utils import ffmpeg_locator

ProgressCb = Optional[Callable[[str, float], None]]
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.6-flash:generateContent"
ELEVENLABS_TTS_URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
DEFAULT_VOICE_ID = "21m00Tcm4TlvDq8ikWAM"  # Rachel
TURN_GAP_SECONDS = 0.6
MAX_TURNS = 40

SUPPORT_LANGUAGES = {
    "es": "Spanish", "fr": "French", "de": "German", "pt": "Portuguese",
    "it": "Italian", "hi": "Hindi", "ja": "Japanese", "ko": "Korean",
    "zh": "Chinese", "ar": "Arabic", "ru": "Russian", "tr": "Turkish",
    "id": "Indonesian", "nl": "Dutch", "pl": "Polish", "en": "English",
}


class DubbingError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# 1. Diarization
# ---------------------------------------------------------------------------


def diarize(transcript: Dict[str, Any], audio_wav: str) -> List[Dict[str, Any]]:
    """Return speaker turns: [{"speaker": "SPEAKER_00", "start", "end", "text"}]."""
    segments = [
        {"start": float(s["start"]), "end": float(s["end"]), "text": str(s["text"]).strip()}
        for s in transcript.get("segments", []) if str(s.get("text", "")).strip()
    ]
    if not segments:
        raise DubbingError("Transcript has no segments to dub.")

    turns = _diarize_pyannote(audio_wav, segments)
    if turns is None:
        turns = _diarize_pause_based(segments)
    return turns[:MAX_TURNS]


def _diarize_pause_based(segments: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Pause-based turn detection: long silences switch the speaker, capped at 2."""
    turns: List[Dict[str, Any]] = []
    speaker = "SPEAKER_00"
    current: Optional[Dict[str, Any]] = None
    for seg in segments:
        if current is None:
            current = {"speaker": speaker, "start": seg["start"], "end": seg["end"], "text": seg["text"]}
            continue
        gap = seg["start"] - current["end"]
        if gap > TURN_GAP_SECONDS:
            turns.append(current)
            speaker = "SPEAKER_01" if speaker == "SPEAKER_00" else "SPEAKER_00"
            current = {"speaker": speaker, "start": seg["start"], "end": seg["end"], "text": seg["text"]}
        else:
            current["end"] = seg["end"]
            current["text"] += " " + seg["text"]
    if current:
        turns.append(current)
    # Merge down to two dominant speakers when the alternation created more.
    if len({t["speaker"] for t in turns}) > 2:
        for t in turns:
            t["speaker"] = "SPEAKER_01" if t["start"] % 2 >= 1 else "SPEAKER_00"
    return turns


def _diarize_pyannote(audio_wav: str, segments: List[Dict[str, Any]]) -> Optional[List[Dict[str, Any]]]:
    """High-quality diarization via pyannote.audio; None when unavailable."""
    token = config.get_setting("huggingface_token")
    if not token:
        return None
    try:
        from pyannote.audio import Pipeline  # type: ignore

        pipeline = Pipeline.from_pretrained("pyannote/speaker-diarization-3.1", use_auth_token=token)
        annotation = pipeline(audio_wav)
    except Exception:
        return None

    # Collect speaker intervals from the annotation.
    intervals: List[Tuple[float, float, str]] = []
    for turn, _, label in annotation.itertracks(yield_label=True):
        intervals.append((float(turn.start), float(turn.end), str(label)))
    if not intervals:
        return None

    # Assign each transcript segment to the speaker covering its midpoint.
    labelled: List[Dict[str, Any]] = []
    for seg in segments:
        midpoint = (seg["start"] + seg["end"]) / 2.0
        speaker = "SPEAKER_00"
        best_overlap = 0.0
        for start, end, label in intervals:
            overlap = min(midpoint, end) - max(midpoint, start)
            if overlap > best_overlap:
                best_overlap = overlap
                speaker = label
        labelled.append({**seg, "speaker": speaker})

    # Merge consecutive same-speaker segments into turns.
    turns: List[Dict[str, Any]] = []
    for seg in labelled:
        if turns and turns[-1]["speaker"] == seg["speaker"] and seg["start"] - turns[-1]["end"] < TURN_GAP_SECONDS * 2:
            turns[-1]["end"] = seg["end"]
            turns[-1]["text"] += " " + seg["text"]
        else:
            turns.append({**seg})
    return turns


# ---------------------------------------------------------------------------
# 2. Syllabic translation
# ---------------------------------------------------------------------------

_VOWELS = re.compile(r"[aeiouyáéíóúüñäöåæøàèìòùâêîôûç]", re.IGNORECASE)


def count_syllables(text: str) -> int:
    """Vowel-group heuristic; good enough to constrain translation length."""
    groups = _VOWELS.findall(text)
    count = max(1, len(groups))
    return count


def translate_turns(
    turns: List[Dict[str, Any]], target_language: str
) -> List[Dict[str, Any]]:
    """Batch-translate all turns with a syllable-preserving prompt."""
    language_name = SUPPORT_LANGUAGES.get(target_language, target_language)
    api_key = config.get_setting("gemini_api_key")
    if not api_key:
        raise DubbingError("No Gemini API key configured (Settings -> API Keys).")

    payload_turns = []
    for idx, turn in enumerate(turns):
        syllables = count_syllables(turn["text"])
        payload_turns.append({"id": idx, "speaker": turn["speaker"], "syllables": syllables, "text": turn["text"]})

    prompt = (
        f"Translate the following {len(payload_turns)} dialogue turns from their source language to {language_name}.\n"
        "STRICT REQUIREMENTS:\n"
        "1. Preserve the original syllable count of each turn within a +/-10% margin "
        "(the translation will be lip-synced to the original speech timing).\n"
        "2. Keep the meaning and tone natural and conversational.\n"
        "3. Keep speaker labels unchanged.\n\n"
        "Respond with ONLY valid JSON: {\"turns\": [{\"id\": int, \"text\": str}]}\n\n"
        "TURNS:\n"
        + json.dumps(payload_turns, ensure_ascii=False)
    )
    try:
        response = httpx.post(
            GEMINI_URL,
            headers={
                "x-goog-api-key": api_key,
                "Content-Type": "application/json",
            },
            json={
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": 0.3,
                    "responseMimeType": "application/json",
                    "maxOutputTokens": 4096,
                },
            },
            timeout=120.0,
        )
    except httpx.HTTPError as exc:
        raise DubbingError(f"Gemini translation request failed: {exc}") from exc
    if response.status_code >= 400:
        raise DubbingError(f"Gemini error HTTP {response.status_code}: {response.text[:300]}")
    try:
        raw = response.json()["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(raw)
    except (KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
        raise DubbingError("Gemini returned invalid translation JSON.") from exc

    translated = {int(t.get("id", -1)): str(t.get("text", "")).strip() for t in parsed.get("turns", [])}
    output: List[Dict[str, Any]] = []
    for idx, turn in enumerate(turns):
        text = translated.get(idx) or turn["text"]  # graceful fallback to source text
        output.append({**turn, "translated": text})
    return output


# ---------------------------------------------------------------------------
# 3. Per-turn synthesis + 4. Ducking mixdown
# ---------------------------------------------------------------------------


def synthesize_turns(
    turns: List[Dict[str, Any]], dest_dir: Path, voice_id: str = "",
    progress_cb: ProgressCb = None,
) -> List[Dict[str, Any]]:
    """Render each translated turn to MP3 and attach its local path."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    api_key = config.get_setting("elevenlabs_api_key")
    if not api_key:
        raise DubbingError("No ElevenLabs API key configured (Settings -> API Keys).")
    resolved_voice = voice_id or config.get_setting("cloned_voice_id") or \
        config.get_setting("elevenlabs_voice_id") or DEFAULT_VOICE_ID
    speaker_voices: Dict[str, str] = {}
    output: List[Dict[str, Any]] = []
    for idx, turn in enumerate(turns):
        if turn["speaker"] not in speaker_voices:
            speaker_voices[turn["speaker"]] = resolved_voice
        url = ELEVENLABS_TTS_URL.format(voice_id=speaker_voices[turn["speaker"]])
        try:
            response = httpx.post(
                url,
                headers={"xi-api-key": api_key, "Accept": "audio/mpeg", "Content-Type": "application/json"},
                json={
                    "text": turn["translated"],
                    "model_id": "eleven_multilingual_v2",
                    "voice_settings": {"stability": 0.45, "similarity_boost": 0.8, "style": 0.3},
                },
                timeout=180.0,
            )
        except httpx.HTTPError as exc:
            raise DubbingError(f"ElevenLabs TTS failed on turn {idx}: {exc}") from exc
        if response.status_code >= 400:
            raise DubbingError(
                f"ElevenLabs TTS error HTTP {response.status_code} on turn {idx}: {response.text[:200]}"
            )
        path = dest_dir / f"turn_{idx:03d}.mp3"
        path.write_bytes(response.content)
        output.append({**turn, "audio_path": str(path)})
        if progress_cb:
            progress_cb(f"Synthesizing turn {idx + 1}/{len(turns)}", (idx + 1) / len(turns))
    return output


def mix_dubbed_audio(
    source_video: str, turns: List[Dict[str, Any]], out_path: Path,
    ducking_db: float = -16.0,
) -> Path:
    """Duck the original bed to `ducking_db` and overlay the dub turns at 0 dB."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if not turns:
        raise DubbingError("No synthesized turns to mix.")

    inputs = ["-i", source_video]
    filter_parts = ["[0:a]aresample=48000,aformat=channel_layouts=stereo,volume=%sdB[bg];" % ducking_db]
    mix_labels = []
    for idx, turn in enumerate(turns):
        delay_ms = int(max(0.0, float(turn["start"])) * 1000)
        inputs += ["-i", turn["audio_path"]]
        label = f"d{idx}"
        filter_parts.append(
            f"[{idx + 1}:a]aresample=48000,aformat=channel_layouts=stereo,"
            f"adelay={delay_ms}|{delay_ms},volume=0dB[{label}];"
        )
        mix_labels.append(f"[{label}]")

    inputs_count = len(turns) + 1
    filter_parts.append(
        f"[bg]{''.join(mix_labels)}amix=inputs={inputs_count}:normalize=0:duration=first[mix]"
    )
    command = [
        ffmpeg_locator.ffmpeg(),
        "-hide_banner", "-loglevel", "error", "-y",
        *inputs,
        "-filter_complex", "".join(filter_parts),
        "-map", "0:v:0", "-map", "[mix]",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
        "-movflags", "+faststart",
        str(out_path),
    ]
    completed = subprocess.run(
        command, capture_output=True, text=True, timeout=1800, creationflags=CREATE_NO_WINDOW
    )
    if completed.returncode != 0 or not out_path.exists():
        raise DubbingError(f"Audio ducking mixdown failed: {completed.stderr.strip()[:500]}")
    return out_path


def run_dubbing_pipeline(
    source_video: str,
    transcript: Dict[str, Any],
    dest_dir: Path,
    target_language: str,
    voice_id: str = "",
    ducking: bool = True,
    ducking_db: float = -16.0,
    progress_cb: ProgressCb = None,
) -> Dict[str, str]:
    """Full dubbing run; returns {"video_path", "language", "turns"}."""
    dest_dir.mkdir(parents=True, exist_ok=True)

    if progress_cb:
        progress_cb("Diarizing speakers", 0.05)
    from services.transcription_service import extract_audio

    wav_path = extract_audio(source_video)
    try:
        turns = diarize(transcript, wav_path)
    finally:
        try:
            os.unlink(wav_path)
        except OSError:
            pass

    if progress_cb:
        progress_cb("Translating with syllabic matching (Gemini)", 0.2)
    turns = translate_turns(turns, target_language)

    if progress_cb:
        progress_cb("Synthesizing cloned voices (ElevenLabs)", 0.35)
    turns = synthesize_turns(turns, dest_dir, voice_id=voice_id, progress_cb=progress_cb)

    if progress_cb:
        progress_cb("Mixing ducked audio & muxing (FFmpeg)", 0.8)
    out_path = dest_dir / f"dubbed_{target_language}.mp4"
    if ducking:
        mix_dubbed_audio(source_video, turns, out_path, ducking_db=ducking_db)
    else:
        _mux_without_ducking(source_video, turns, out_path)

    if progress_cb:
        progress_cb("Dubbing complete", 1.0)
    return {"video_path": str(out_path), "language": target_language, "turns": len(turns)}


def _mux_without_ducking(source_video: str, turns: List[Dict[str, Any]], out_path: Path) -> Path:
    """Replace the original audio entirely with the dub (no bed)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    inputs = ["-i", source_video]
    filter_parts = []
    for idx, turn in enumerate(turns):
        delay_ms = int(max(0.0, float(turn["start"])) * 1000)
        inputs += ["-i", turn["audio_path"]]
        filter_parts.append(
            f"[{idx + 1}:a]aresample=48000,aformat=channel_layouts=stereo,"
            f"adelay={delay_ms}|{delay_ms}[d{idx}];"
        )
    labels = "".join(f"[d{idx}]" for idx in range(len(turns)))
    filter_parts.append(f"{labels}amix=inputs={len(turns)}:normalize=0:duration=longest[aout]")
    command = [
        ffmpeg_locator.ffmpeg(),
        "-hide_banner", "-loglevel", "error", "-y",
        *inputs,
        "-filter_complex", "".join(filter_parts),
        "-map", "0:v:0", "-map", "[aout]",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
        "-movflags", "+faststart",
        str(out_path),
    ]
    completed = subprocess.run(
        command, capture_output=True, text=True, timeout=1800, creationflags=CREATE_NO_WINDOW
    )
    if completed.returncode != 0 or not out_path.exists():
        raise DubbingError(f"Audio mux failed: {completed.stderr.strip()[:500]}")
    return out_path
