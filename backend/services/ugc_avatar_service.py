"""AI UGC Avatar Studio (Module 5).

Pipeline:
1. Script generation — Gemini 3.6 Flash writes a high-converting ~30 s UGC
   script in four blocks: [3 s Hook, 10 s Problem, 12 s Solution, 5 s CTA].
2. Visual actor — Fal.ai `fal-ai/flux-pro/v2` renders a photorealistic,
   front-facing 9:16 portrait matching the user's avatar parameters.
3. Voice track — ElevenLabs Multilingual v2 TTS (optional voice cloning).
4. Lip-sync — Sync Labs (`https://api.synclabs.so/video`) animates the avatar
   against the voice track; falls back to Fal.ai SadTalker.

All external calls use httpx with explicit timeouts and user-presentable
error messages.
"""
from __future__ import annotations

import json
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import httpx

import config
from utils import ffmpeg_locator

ProgressCb = Optional[Callable[[str, float], None]]
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.6-flash:generateContent"
FAL_FLUX_URL = "https://fal.run/fal-ai/flux-pro/v2"
FAL_LIPSYNC_URL = "https://fal.run/fal-ai/sadtalker"
SYNCLABS_SUBMIT_URL = "https://api.synclabs.so/video"
ELEVENLABS_TTS_URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
ELEVENLABS_CLONE_URL = "https://api.elevenlabs.io/v1/voices/add"
DEFAULT_VOICE_ID = "21m00Tcm4TlvDq8ikWAM"  # Rachel

SCRIPT_PROMPT = """You are a world-class UGC (user-generated content) ad scriptwriter.
Write a high-converting ~30 second UGC video script for the product described below.

Structure the script in EXACTLY four blocks with these target durations:
- "hook": ~3 seconds (first 15 words must stop the scroll)
- "problem": ~10 seconds (agitate a real pain point)
- "solution": ~12 seconds (show the product fixing it, include proof/benefit)
- "cta": ~5 seconds (direct call to action)

Tone: {tone}. Audience: {audience}.
{"product_url": "...", "product_brief": "..."} will be provided.

Respond with ONLY valid JSON:
{{"hook": {{"text": str, "visual_direction": str}},
"problem": {{"text": str, "visual_direction": str}},
"solution": {{"text": str, "visual_direction": str}},
"cta": {{"text": str, "visual_direction": str}}}}"""


class UGCError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# 1. Script generation
# ---------------------------------------------------------------------------


def _gemini_json(prompt: str) -> Dict[str, Any]:
    api_key = config.get_setting("gemini_api_key")
    if not api_key:
        raise UGCError("No Gemini API key configured (Settings -> API Keys).")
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
                    "temperature": 0.8,
                    "responseMimeType": "application/json",
                    "maxOutputTokens": 2048,
                },
            },
            timeout=90.0,
        )
    except httpx.HTTPError as exc:
        raise UGCError(f"Gemini request failed: {exc}") from exc
    if response.status_code >= 400:
        raise UGCError(f"Gemini error HTTP {response.status_code}: {response.text[:300]}")
    try:
        raw = response.json()["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError, TypeError) as exc:
        raise UGCError("Gemini returned an empty completion.") from exc
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        start, end = raw.find("{"), raw.rfind("}")
        if start >= 0 and end > start:
            return json.loads(raw[start:end + 1])
        raise UGCError("Gemini did not return valid JSON for the script.")


def generate_script(
    product_url: str = "", product_brief: str = "", tone: str = "casual and authentic",
    audience: str = "general consumers",
) -> Dict[str, Any]:
    """Return {"hook","problem","solution","cta"} blocks with text + visual_direction."""
    context_parts = []
    if product_url:
        context_parts.append(f"Product landing page: {product_url}")
    if product_brief:
        context_parts.append(f"Product brief: {product_brief}")
    if not context_parts:
        raise UGCError("Provide a product landing page URL or a short product brief.")
    prompt = (
        SCRIPT_PROMPT.format(tone=tone, audience=audience)
        + "\n\n"
        + "\n".join(context_parts)
    )
    script = _gemini_json(prompt)
    for block in ("hook", "problem", "solution", "cta"):
        entry = script.get(block)
        if not isinstance(entry, dict) or not str(entry.get("text", "")).strip():
            raise UGCError(f"Generated script is missing the '{block}' block.")
    return script


# ---------------------------------------------------------------------------
# 2. Portrait generation (Fal.ai Flux)
# ---------------------------------------------------------------------------


def build_portrait_prompt(params: Dict[str, Any]) -> str:
    age = params.get("age", "25")
    gender = params.get("gender", "female")
    look = params.get("look", "friendly, relatable")
    outfit = params.get("outfit", "casual modern streetwear")
    setting = params.get("setting", "a cozy well-lit living room")
    style = params.get("style", "smartphone selfie aesthetic, UGC ad")
    return (
        f"Photorealistic vertical 9:16 portrait photo of a {age}-year-old {gender} person "
        f"with a {look} appearance, wearing {outfit}, standing in {setting}. "
        f"Front-facing, looking directly into the camera, warm natural expression, "
        f"soft window lighting, shallow depth of field, {style}, "
        "ultra realistic skin texture, shot on a phone camera, no text, no watermark."
    )


def generate_avatar_portrait(params: Dict[str, Any], dest_dir: Path) -> Dict[str, str]:
    """Call Fal.ai Flux 2 and download the 9:16 portrait locally.

    Returns {"image_path", "image_url"} — the hosted URL is reused for lip-sync.
    """
    fal_key = config.get_setting("fal_key")
    if not fal_key:
        raise UGCError("No Fal.ai API key configured (Settings -> API Keys).")
    payload = {
        "prompt": build_portrait_prompt(params),
        "image_size": "portrait" if "portrait" in params.get("aspect", "portrait") else params.get("aspect", "portrait"),
        "num_images": 1,
        "enable_safety_checker": True,
    }
    try:
        response = httpx.post(
            FAL_FLUX_URL,
            headers={"Authorization": f"Key {fal_key}", "Content-Type": "application/json"},
            json=payload,
            timeout=180.0,
        )
    except httpx.HTTPError as exc:
        raise UGCError(f"Fal.ai request failed: {exc}") from exc
    if response.status_code >= 400:
        raise UGCError(f"Fal.ai error HTTP {response.status_code}: {response.text[:300]}")
    data = response.json()
    images = data.get("images") or []
    if not images or not images[0].get("url"):
        raise UGCError("Fal.ai did not return an image URL.")
    image_url = images[0]["url"]

    dest_dir.mkdir(parents=True, exist_ok=True)
    image_path = dest_dir / f"avatar_{uuid.uuid4().hex[:8]}.jpg"
    try:
        with httpx.stream("GET", image_url, timeout=120.0, follow_redirects=True) as stream:
            stream.raise_for_status()
            with open(image_path, "wb") as handle:
                for chunk in stream.iter_bytes():
                    handle.write(chunk)
    except httpx.HTTPError as exc:
        raise UGCError(f"Failed to download generated portrait: {exc}") from exc
    return {"image_path": str(image_path), "image_url": image_url}


# ---------------------------------------------------------------------------
# 3. Voice track (ElevenLabs Multilingual v2)
# ---------------------------------------------------------------------------


def clone_voice(sample_paths: List[str], name: str = "ElectroShorts Clone") -> str:
    """Create an Instant Voice Clone from sample audio files; returns voice_id."""
    api_key = config.get_setting("elevenlabs_api_key")
    if not api_key:
        raise UGCError("No ElevenLabs API key configured (Settings -> API Keys).")
    files = []
    try:
        for path in sample_paths[:5]:
            files.append(("files", (Path(path).name, open(path, "rb"), "audio/mpeg")))
        response = httpx.post(
            ELEVENLABS_CLONE_URL,
            headers={"xi-api-key": api_key},
            data={"name": name},
            files=files,
            timeout=120.0,
        )
    except httpx.HTTPError as exc:
        raise UGCError(f"ElevenLabs voice clone request failed: {exc}") from exc
    finally:
        for _, (_, handle, _) in files:
            try:
                handle.close()
            except Exception:
                pass
    if response.status_code >= 400:
        raise UGCError(f"ElevenLabs clone error HTTP {response.status_code}: {response.text[:300]}")
    voice_id = response.json().get("voice_id")
    if not voice_id:
        raise UGCError("ElevenLabs did not return a voice_id.")
    config.set_setting("cloned_voice_id", voice_id)
    return voice_id


def synthesize_speech(text: str, dest_path: Path, voice_id: str = "", language: str = "en") -> Path:
    api_key = config.get_setting("elevenlabs_api_key")
    if not api_key:
        raise UGCError("No ElevenLabs API key configured (Settings -> API Keys).")
    resolved_voice = voice_id or config.get_setting("cloned_voice_id") or \
        config.get_setting("elevenlabs_voice_id") or DEFAULT_VOICE_ID
    url = ELEVENLABS_TTS_URL.format(voice_id=resolved_voice)
    payload = {
        "text": text,
        "model_id": "eleven_multilingual_v2",
        "language_code": language,
        "voice_settings": {"stability": 0.5, "similarity_boost": 0.75, "style": 0.4},
    }
    try:
        response = httpx.post(
            url,
            headers={"xi-api-key": api_key, "Accept": "audio/mpeg", "Content-Type": "application/json"},
            json=payload,
            timeout=180.0,
        )
    except httpx.HTTPError as exc:
        raise UGCError(f"ElevenLabs TTS request failed: {exc}") from exc
    if response.status_code >= 400:
        raise UGCError(f"ElevenLabs TTS error HTTP {response.status_code}: {response.text[:300]}")
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    dest_path.write_bytes(response.content)
    return dest_path


def _concat_audio(chunks: List[Path], out_path: Path) -> Path:
    """Concatenate block audio with a 0.35 s gap using the bundled ffmpeg."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    inputs: List[str] = []
    for chunk in chunks:
        inputs += ["-i", str(chunk)]
    filter_parts = []
    for idx in range(len(chunks)):
        filter_parts.append(f"[{idx}:a]aresample=48000,aformat=channel_layouts=stereo[a{idx}];")
        if idx < len(chunks) - 1:
            filter_parts.append(f"aevalsrc=0:d=0.35:s=48000[g{idx}];")
    mix_in = "[a0]"
    for idx in range(1, len(chunks)):
        mix_in += f"[g{idx - 1}][a{idx}]"
    filter_parts.append(f"{mix_in}concat=n={len(chunks) * 2 - 1}:v=0:a=1[out]")
    filter_complex = "".join(filter_parts)
    command = [
        ffmpeg_locator.ffmpeg(),
        "-hide_banner", "-loglevel", "error", "-y",
        *inputs,
        "-filter_complex", filter_complex,
        "-map", "[out]",
        "-c:a", "libmp3lame", "-q:a", "2",
        str(out_path),
    ]
    completed = subprocess.run(
        command, capture_output=True, text=True, timeout=300, creationflags=CREATE_NO_WINDOW
    )
    if completed.returncode != 0 or not out_path.exists():
        raise UGCError(f"Audio assembly failed: {completed.stderr.strip()[:300]}")
    return out_path


def build_voice_track(script: Dict[str, Any], dest_dir: Path, voice_id: str = "") -> Path:
    """Render each script block to speech and concatenate into one voice track."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    chunks: List[Path] = []
    for block in ("hook", "problem", "solution", "cta"):
        text = str(script[block]["text"]).strip()
        chunk = dest_dir / f"voice_{block}.mp3"
        synthesize_speech(text, chunk, voice_id=voice_id)
        chunks.append(chunk)
    return _concat_audio(chunks, dest_dir / "voice_full.mp3")


# ---------------------------------------------------------------------------
# 4. Lip-sync (Sync Labs primary, Fal.ai SadTalker fallback)
# ---------------------------------------------------------------------------


def _upload_public_asset(local_path: Path, content_type: str) -> str:
    """Get a public HTTPS URL for a local asset.

    Order: Cloudflare R2 / S3 (when configured) -> Fal.ai storage. Sync Labs
    must be able to fetch both the avatar image and the voice track.
    """
    from services.cloud_storage_service import upload_public_bytes

    data = local_path.read_bytes()
    url = upload_public_bytes(data, local_path.name, content_type)
    if url:
        return url
    fal_key = config.get_setting("fal_key")
    if not fal_key:
        raise UGCError(
            "Lip-sync requires a public asset host. Configure R2 credentials or a Fal.ai key in Settings."
        )
    try:
        initiate = httpx.post(
            "https://rest.alpha.fal.ai/storage/upload/initiate",
            headers={"Authorization": f"Key {fal_key}", "Content-Type": "application/json"},
            json={"content_type": content_type},
            timeout=30.0,
        )
        initiate.raise_for_status()
        payload = initiate.json()
        upload_url, file_url = payload.get("upload_url"), payload.get("file_url")
        if not upload_url or not file_url:
            raise UGCError("Fal storage did not return upload URLs.")
        put = httpx.put(upload_url, content=data, headers={"Content-Type": content_type}, timeout=300.0)
        put.raise_for_status()
        return file_url
    except httpx.HTTPError as exc:
        raise UGCError(f"Fal storage upload failed: {exc}") from exc


def lipsync_synclabs(image_url: str, audio_url: str, poll_seconds: int = 600) -> str:
    """Submit a Sync Labs job and poll until the animated video URL is ready."""
    api_key = config.get_setting("synclabs_api_key")
    if not api_key:
        raise UGCError("No Sync Labs API key configured (Settings -> API Keys).")
    headers = {"x-api-key": api_key, "Content-Type": "application/json"}
    payload = {
        "model": config.get_setting("synclabs_model", "sync-2.0"),
        "input": [
            {"type": "video", "url": image_url},
            {"type": "audio", "url": audio_url},
        ],
        "config": {"sync_mode": "cut_off"},
    }
    try:
        response = httpx.post(SYNCLABS_SUBMIT_URL, headers=headers, json=payload, timeout=60.0)
        if response.status_code >= 400:
            # Legacy single-image API shape fallback.
            payload = {"model": "sync-1.7", "image_url": image_url,
                       "audio_url": audio_url, "sync_mode": "cut_off"}
            response = httpx.post(SYNCLABS_SUBMIT_URL, headers=headers, json=payload, timeout=60.0)
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPError as exc:
        raise UGCError(f"Sync Labs request failed: {exc}") from exc
    job_id = str(data.get("id") or data.get("request_id") or "")
    if not job_id:
        raise UGCError("Sync Labs did not return a job id.")

    deadline = time.time() + poll_seconds
    while time.time() < deadline:
        try:
            poll = httpx.get(f"{SYNCLABS_SUBMIT_URL}/{job_id}", headers=headers, timeout=30.0)
            poll.raise_for_status()
            status = poll.json()
        except httpx.HTTPError as exc:
            raise UGCError(f"Sync Labs polling failed: {exc}") from exc
        state = str(status.get("status", "")).upper()
        if state in ("COMPLETED", "SUCCESS", "DONE"):
            url = str(status.get("url") or status.get("video_url") or "")
            if not url and isinstance(status.get("output"), list) and status["output"]:
                url = str((status["output"][0] or {}).get("url") or "")
            if not url:
                raise UGCError("Sync Labs completed but returned no video URL.")
            return url
        if state in ("FAILED", "ERROR", "REJECTED"):
            raise UGCError(f"Sync Labs job failed: {status.get('error') or state}")
        time.sleep(5)
    raise UGCError("Sync Labs job timed out.")


def lipsync_fal(image_url: str, audio_url: str) -> str:
    """Fal.ai SadTalker fallback (image + audio -> talking-head video URL)."""
    fal_key = config.get_setting("fal_key")
    if not fal_key:
        raise UGCError("Fal.ai fallback requires a Fal.ai API key.")
    try:
        response = httpx.post(
            FAL_LIPSYNC_URL,
            headers={"Authorization": f"Key {fal_key}", "Content-Type": "application/json"},
            json={
                "image_url": image_url,
                "audio_url": audio_url,
                "still_mode": False,
                "preprocess": "full",
            },
            timeout=600.0,
        )
    except httpx.HTTPError as exc:
        raise UGCError(f"Fal.ai lip-sync request failed: {exc}") from exc
    if response.status_code >= 400:
        raise UGCError(f"Fal.ai lip-sync error HTTP {response.status_code}: {response.text[:300]}")
    url = response.json().get("video", {}).get("url") if isinstance(response.json().get("video"), dict) else None
    url = url or response.json().get("video_url")
    if not url:
        raise UGCError("Fal.ai lip-sync returned no video URL.")
    return url


def download_result(url: str, dest_dir: Path) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    out_path = dest_dir / f"ugc_avatar_{uuid.uuid4().hex[:8]}.mp4"
    try:
        with httpx.stream("GET", url, timeout=300.0, follow_redirects=True) as stream:
            stream.raise_for_status()
            with open(out_path, "wb") as handle:
                for chunk in stream.iter_bytes():
                    handle.write(chunk)
    except httpx.HTTPError as exc:
        raise UGCError(f"Failed to download lip-synced video: {exc}") from exc
    return out_path


def run_ugc_pipeline(
    script: Dict[str, Any],
    avatar_params: Dict[str, Any],
    dest_dir: Path,
    progress_cb: ProgressCb = None,
    lipsync_provider: str = "synclabs",
) -> Dict[str, str]:
    """Full studio run: portrait -> voice -> lip-sync. Returns paths + urls."""
    if progress_cb:
        progress_cb("Generating AI actor portrait (Fal.ai Flux)", 0.05)
    portrait = generate_avatar_portrait(avatar_params, dest_dir)

    if progress_cb:
        progress_cb("Synthesizing voice track (ElevenLabs)", 0.35)
    voice_track = build_voice_track(script, dest_dir, voice_id=str(avatar_params.get("voice_id", "")))

    if progress_cb:
        progress_cb("Publishing assets for lip-sync", 0.55)
    image_url = portrait.get("image_url") or _upload_public_asset(Path(portrait["image_path"]), "image/jpeg")
    audio_url = _upload_public_asset(voice_track, "audio/mpeg")

    if progress_cb:
        progress_cb("Animating avatar lips (lip-sync)", 0.7)
    try:
        if lipsync_provider == "fal":
            video_url = lipsync_fal(image_url, audio_url)
        else:
            video_url = lipsync_synclabs(image_url, audio_url)
    except UGCError:
        if lipsync_provider == "synclabs":
            video_url = lipsync_fal(image_url, audio_url)  # automatic fallback
        else:
            raise

    if progress_cb:
        progress_cb("Downloading final avatar video", 0.95)
    video_path = download_result(video_url, dest_dir)
    if progress_cb:
        progress_cb("UGC avatar ready", 1.0)
    return {"video_path": str(video_path), "video_url": video_url, "image_path": portrait["image_path"]}
