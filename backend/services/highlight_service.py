"""Highlight & hook detection (Module 2.3).

In Fast Cloud mode, sends the timestamped transcript to Google Gemini 3.6 Flash and requires
structured JSON output describing 5-6 vertical clips:

    {"clips": [{"title", "seo_title", "seo_description", "start_time",
                "end_time", "hook_score", "rationale", "layout_type": "solo"|"split"}]}

Falls back to a local Ollama server (OpenAI-compatible endpoint at
http://127.0.0.1:11434/v1) when no Gemini key is configured, and finally to a
heuristic scorer. Offline mode skips Gemini and any non-loopback Ollama endpoint.

Clip boundaries are snapped strictly to complete spoken sentences: boundaries
move to the nearest transcript segment gap and never cut mid-phrase.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import math
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

import httpx

import config

GEMINI_MODELS = ("gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-flash-latest")
REQUEST_TIMEOUT = 90.0

logger = logging.getLogger(__name__)

MIN_CLIP_SECONDS = 20.0
MAX_CLIP_SECONDS = 50.0
SNAP_WINDOW_SECONDS = 2.5

SYSTEM_PROMPT = """You are an elite short-form video editor who finds viral moments in long videos.
You will receive a transcript with timestamps. Identify the 5 to 6 most engaging, self-contained moments
suitable for YouTube Shorts / TikTok / Instagram Reels.

STRICT RULES:
1. Every clip must start and end on a complete spoken sentence. Never cut mid-phrase or mid-word.
2. Choose each clip's natural duration between {min_s} and {max_s} seconds based strictly on where the
   best self-contained scene begins and completes—do not pad weak endings or cut strong moments to force a uniform length.
3. "hook_score" is an integer 0-100 rating viral potential (strong hooks, emotional peaks,
   surprising facts, controversy, actionable value).
4. "title" is a punchy 4-8 word clickbait-style title for the clip.
5. "rationale" is one sentence explaining why this moment will retain viewers.
6. "layout_type": use "split" ONLY when two different people speak in the clip for most of its
   duration (interview/podcast exchange). Otherwise use "solo".
7. Prefer moments that do not need prior context to be understood.
8. "seo_title": a search-optimized YouTube Shorts / Reels title (max 70 chars) with clear keywords.
9. "seo_description": a 2-3 sentence SEO description summarizing the value/story of this clip plus 3-5 relevant hashtags (e.g. #Shorts #Reels).

Respond with ONLY valid JSON in exactly this shape:
{{"clips": [{{"title": str, "seo_title": str, "seo_description": str, "start_time": float, "end_time": float, "hook_score": int,
"rationale": str, "layout_type": "solo"|"split"}}]}}"""


class HighlightError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Prompt construction
# ---------------------------------------------------------------------------


def build_transcript_block(transcript: Dict[str, Any], max_chars: int = 120_000) -> str:
    """Compact `[123.4s] text` transcript lines for the model."""
    lines: List[str] = []
    size = 0
    for seg in transcript.get("segments", []):
        line = f"[{seg['start']:.1f}s] {seg['text']}"
        size += len(line) + 1
        if size > max_chars:
            lines.append("[...transcript truncated...]")
            break
        lines.append(line)
    return "\n".join(lines) if lines else "[empty transcript]"


def _extract_json(raw: str) -> Dict[str, Any]:
    if not isinstance(raw, str):
        raise HighlightError("Model returned a non-text completion.")
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if match:
            try:
                return json.loads(match.group(0))
            except json.JSONDecodeError:
                pass
        raise HighlightError("Model did not return parseable JSON.")


# ---------------------------------------------------------------------------
# Providers
# ---------------------------------------------------------------------------


def _call_gemini(prompt: str) -> str:
    api_key = config.get_setting("gemini_api_key")
    if not api_key:
        raise HighlightError("No Gemini API key configured.")

    last_error: Optional[Exception] = None
    for model_name in GEMINI_MODELS:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
        try:
            response = httpx.post(
                url,
                headers={
                    "x-goog-api-key": api_key,
                    "Content-Type": "application/json",
                },
                json={
                    "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                    "generationConfig": {
                        "temperature": 0.4,
                        "responseMimeType": "application/json",
                        "maxOutputTokens": 8192,
                    },
                },
                timeout=15.0,
            )
        except httpx.HTTPError as exc:
            last_error = HighlightError(f"Gemini request failed ({model_name}): {exc}")
            continue

        if response.status_code == 403:
            raise HighlightError("Gemini rejected the API key (HTTP 403).")
        if response.status_code in (404, 429, 503):
            # Model unavailable, deprecated or overloaded -> try next fallback model
            logger.warning("Gemini model %s returned HTTP %d: %s. Trying fallback model...", model_name, response.status_code, response.text[:150])
            last_error = HighlightError(f"Gemini model {model_name} HTTP {response.status_code}: {response.text[:200]}")
            continue
        if response.status_code >= 400:
            last_error = HighlightError(f"Gemini error HTTP {response.status_code}: {response.text[:300]}")
            continue

        try:
            data = response.json()
            return data["candidates"][0]["content"]["parts"][0]["text"]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            last_error = HighlightError(f"Gemini ({model_name}) returned an invalid or empty completion.")
            continue

    raise last_error or HighlightError("All Gemini models failed.")


GROQ_HIGHLIGHT_MODELS = ("qwen/qwen3.8-27b", "openai/gpt-oss-120b", "openai/gpt-oss-20b")


def _call_groq(prompt: str) -> str:
    api_key = config.get_setting("groq_api_key")
    if not api_key:
        raise HighlightError("No Groq API key configured.")
    last_error: Optional[Exception] = None
    for model_name in GROQ_HIGHLIGHT_MODELS:
        try:
            response = httpx.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model_name,
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.4,
                    "response_format": {"type": "json_object"},
                },
                timeout=30.0,
            )
        except httpx.HTTPError as exc:
            last_error = HighlightError(f"Groq request failed ({model_name}): {exc}")
            continue
        if response.status_code in (401, 403):
            raise HighlightError("Groq rejected the API key.")
        if response.status_code in (404, 429, 503):
            last_error = HighlightError(f"Groq model {model_name} HTTP {response.status_code}")
            continue
        if response.status_code >= 400:
            last_error = HighlightError(f"Groq error HTTP {response.status_code}: {response.text[:250]}")
            continue
        try:
            return response.json()["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError, ValueError):
            last_error = HighlightError(f"Groq ({model_name}) returned invalid completion.")
            continue
    raise last_error or HighlightError("All Groq highlight models failed.")


def _call_ollama(prompt: str) -> str:
    base = config.get_setting("ollama_base_url", "http://127.0.0.1:11434/v1")
    model = config.get_setting("ollama_model", "llama3.1")
    try:
        response = httpx.post(
            f"{base.rstrip('/')}/chat/completions",
            json={
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.4,
                "response_format": {"type": "json_object"},
            },
            timeout=120.0,
        )
    except httpx.HTTPError as exc:
        raise HighlightError(f"Ollama request failed ({base}): {exc}") from exc
    if response.status_code >= 400:
        raise HighlightError(f"Ollama error HTTP {response.status_code}: {response.text[:300]}")
    try:
        return response.json()["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise HighlightError("Ollama returned an invalid or empty completion.") from exc


def _ollama_is_local() -> bool:
    """Offline mode must not send transcripts to a configured remote server."""
    try:
        url = urlsplit(config.get_setting("ollama_base_url", "http://127.0.0.1:11434/v1"))
        if url.scheme not in ("http", "https"):
            return False
        host = url.hostname or ""
        return host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _clean_seo_title(title: str) -> str:
    cleaned = re.sub(r"^\d+\s*[·\-–—|:]\s*", "", str(title or "").strip()).strip()
    return (cleaned or str(title or "").strip() or "Untitled short")[:100]


def clip_transcript_excerpt(transcript: Dict[str, Any], start_time: float, end_time: float, max_chars: int = 320) -> str:
    """Return spoken transcript text falling inside [start_time, end_time]."""
    segments = transcript.get("segments") or []
    parts = [
        str(seg.get("text") or "").strip()
        for seg in segments
        if float(seg.get("end", 0.0)) > start_time - 0.25 and float(seg.get("start", 0.0)) < end_time + 0.25
    ]
    joined = " ".join(part for part in parts if part).strip()
    if not joined:
        words = transcript.get("words") or []
        joined = " ".join(
            str(w.get("word") or "").strip()
            for w in words
            if float(w.get("end", 0.0)) > start_time - 0.25 and float(w.get("start", 0.0)) < end_time + 0.25
        ).strip()
    if len(joined) > max_chars:
        joined = joined[: max_chars - 1].rsplit(" ", 1)[0].rstrip(".,;:") + "…"
    return joined


def _keyword_hashtags(text: str, limit: int = 4) -> List[str]:
    stop = {
        "about", "after", "before", "being", "between", "could", "every", "first",
        "going", "having", "never", "other", "really", "should", "since", "still",
        "their", "there", "these", "thing", "think", "those", "through", "today",
        "under", "until", "using", "where", "which", "while", "would", "yours",
    }
    tags: List[str] = []
    for token in re.findall(r"[A-Za-z][A-Za-z0-9]{2,}", text or ""):
        low = token.lower()
        if low in stop:
            continue
        tag = f"#{token[:1].upper()}{token[1:]}"
        if tag not in tags:
            tags.append(tag)
        if len(tags) >= limit:
            break
    for base in ("#Shorts", "#Reels"):
        if base not in tags:
            tags.append(base)
    return tags[:limit + 2]


def synthesize_clip_seo(
    title: str,
    rationale: str = "",
    transcript_excerpt: str = "",
) -> tuple[str, str]:
    """Build deterministic SEO title and description when AI fields are absent."""
    seo_title = _clean_seo_title(title)
    parts: List[str] = []
    clean_excerpt = str(transcript_excerpt or "").strip()
    clean_rationale = str(rationale or "").strip()
    if clean_excerpt:
        parts.append(f'"{clean_excerpt}"')
    if clean_rationale and clean_rationale.lower() not in clean_excerpt.lower():
        parts.append(clean_rationale)
    if not parts:
        parts.append(f"Watch {seo_title} in full vertical short format.")
    tags = " ".join(_keyword_hashtags(f"{seo_title} {clean_excerpt}"))
    seo_description = f"{' '.join(parts)}\n\n{tags}".strip()
    return seo_title, seo_description


def generate_clip_seo(
    title: str,
    rationale: str = "",
    transcript_excerpt: str = "",
    processing_mode: Optional[str] = None,
) -> tuple[str, str]:
    """Generate SEO title and description via AI when enabled, else synthesize cleanly."""
    fallback_title, fallback_desc = synthesize_clip_seo(title, rationale, transcript_excerpt)
    mode = (processing_mode or config.get_setting("processing_mode", "offline") or "offline").strip().lower()
    if mode != "fast_cloud":
        return fallback_title, fallback_desc
    prompt = (
        "Generate YouTube Shorts / Instagram Reels SEO metadata for this video clip.\n"
        f"Clip title: {fallback_title}\n"
        f"Hook rationale: {rationale or 'High-retention short segment'}\n"
        f"Transcript excerpt: {transcript_excerpt or '(no transcript excerpt)'}\n\n"
        'Return ONLY valid JSON: {"seo_title": str, "seo_description": str}. '
        "Keep seo_title under 70 characters and seo_description to 2-3 sentences plus 3-5 relevant hashtags."
    )
    providers = []
    if config.has_setting("gemini_api_key"):
        providers.append(_call_gemini)
    if config.get_setting("groq_api_key"):
        providers.append(_call_groq)
    for fn in providers:
        try:
            parsed = _extract_json(fn(prompt))
            ai_title = str(parsed.get("seo_title") or "").strip()[:100]
            ai_desc = str(parsed.get("seo_description") or "").strip()[:1000]
            if ai_title and ai_desc:
                return ai_title, ai_desc
        except HighlightError:
            continue
    return fallback_title, fallback_desc


def _normalize_candidates(parsed: Any) -> List[Dict[str, Any]]:
    candidates = parsed.get("clips") if isinstance(parsed, dict) else None
    if not isinstance(candidates, list):
        raise HighlightError("Model returned no clip list.")
    clips = []
    for item in candidates:
        if not isinstance(item, dict):
            continue
        try:
            values = (item["start_time"], item["end_time"], item.get("hook_score", 50))
            if any(isinstance(value, bool) for value in values):
                continue
            start, end, score = (float(value) for value in values)
            if not all(math.isfinite(value) for value in (start, end, score)) or end <= start:
                continue
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        title = str(item.get("title") or "Untitled clip").strip()[:80] or "Untitled clip"
        rationale = str(item.get("rationale") or "").strip()
        seo_title = str(item.get("seo_title") or "").strip()[:100]
        seo_description = str(item.get("seo_description") or "").strip()[:1000]
        clips.append({
            "title": title,
            "seo_title": seo_title,
            "seo_description": seo_description,
            "start_time": start,
            "end_time": end,
            "hook_score": max(0, min(100, int(score))),
            "rationale": rationale,
            "layout_type": "split" if item.get("layout_type") == "split" else "solo",
        })
    if not clips:
        raise HighlightError("Model returned no valid clip proposals.")
    return clips


# ---------------------------------------------------------------------------
# Heuristic fallback (fully offline)
# ---------------------------------------------------------------------------

_HOOK_WORDS = re.compile(
    r"\b(secret|never|nobody|everyone|mistake|truth|why|how|best|worst|free|money|"
    r"insane|crazy|actually|shocking|proof|hack|stop|start|biggest|million|billion)\b",
    re.IGNORECASE,
)


def _heuristic_clips(transcript: Dict[str, Any], count: int) -> List[Dict[str, Any]]:
    segments = transcript.get("segments", [])
    if not segments:
        raise HighlightError("No transcript segments available for highlight detection.")

    ordered = sorted(segments, key=lambda s: float(s["start"]))
    scored: List[tuple[int, int, Dict[str, Any]]] = []
    for idx, seg in enumerate(ordered):
        text = seg.get("text", "")
        score = 55
        score += min(25, len(_HOOK_WORDS.findall(text)) * 9)
        if "?" in text:
            score += 8
        if re.search(r"\d", text):
            score += 6
        words_count = len(text.split())
        if 8 <= words_count <= 45:
            score += 6
        scored.append((min(99, score), idx, seg))
    scored.sort(key=lambda item: -item[0])

    clips: List[Dict[str, Any]] = []
    used_ranges: List[tuple[float, float]] = []
    video_start = float(ordered[0]["start"])
    video_end = float(ordered[-1]["end"])
    total_span = max(0.0, video_end - video_start)

    for score, anchor_idx, seg in scored:
        start = float(seg["start"])
        end = float(seg["end"])

        # Expand forward across consecutive spoken segments until a natural scene/sentence break in [20, 50]s.
        j = anchor_idx + 1
        while j < len(ordered):
            nxt = ordered[j]
            nxt_start = float(nxt["start"])
            nxt_end = float(nxt["end"])
            pause_gap = nxt_start - end
            prev_text = str(ordered[j - 1].get("text") or "").strip()
            if end - start >= MIN_CLIP_SECONDS and (
                nxt_end - start > MAX_CLIP_SECONDS
                or pause_gap >= 0.7
                or prev_text.endswith((".", "!", "?", "।"))
            ):
                break
            if nxt_end - start > MAX_CLIP_SECONDS:
                break
            end = nxt_end
            j += 1

        # Near end of a longer video, prepend prior segments if still shorter than MIN_CLIP_SECONDS.
        k = anchor_idx - 1
        while end - start < MIN_CLIP_SECONDS and k >= 0:
            prev_start = float(ordered[k]["start"])
            if end - prev_start > MAX_CLIP_SECONDS:
                break
            start = prev_start
            k -= 1

        if total_span >= MIN_CLIP_SECONDS and end - start < MIN_CLIP_SECONDS:
            continue
        if end <= start:
            continue
        if any(start < e - 0.5 and end > s + 0.5 for s, e in used_ranges):
            continue

        used_ranges.append((start, end))
        clips.append(
            {
                "title": (seg.get("text", "Highlight").strip()[:60] or "Highlight"),
                "start_time": round(start, 2),
                "end_time": round(end, 2),
                "hook_score": score,
                "rationale": "Scene-aligned segment detected by local heuristic scoring.",
                "layout_type": "solo",
            }
        )
        if len(clips) >= count:
            break

    if not clips:
        # Fallback: evenly partition available timeline bounded inside [20, 50]s when duration >= 20s.
        first_start = float(ordered[0]["start"])
        last_end = float(ordered[-1]["end"])
        span = max(0.0, last_end - first_start)
        if span <= MIN_CLIP_SECONDS:
            clips.append(
                {
                    "title": (ordered[0].get("text", "Highlight").strip()[:60] or "Highlight 1"),
                    "start_time": round(first_start, 2),
                    "end_time": round(max(first_start + 0.5, last_end), 2),
                    "hook_score": 60,
                    "rationale": "Full-duration fallback for short media.",
                    "layout_type": "solo",
                }
            )
        else:
            slice_len = min(MAX_CLIP_SECONDS, max(MIN_CLIP_SECONDS, span / max(1, count)))
            step = max(MIN_CLIP_SECONDS, span / max(1, count))
            for i in range(count):
                c_start = round(first_start + i * step, 2)
                if c_start >= last_end:
                    break
                c_end = round(min(last_end, c_start + slice_len), 2)
                if c_end - c_start < MIN_CLIP_SECONDS:
                    c_start = round(max(first_start, c_end - MIN_CLIP_SECONDS), 2)
                if c_end <= c_start:
                    continue
                clips.append(
                    {
                        "title": (ordered[0].get("text", "Highlight").strip()[:60] or f"Highlight {i + 1}"),
                        "start_time": c_start,
                        "end_time": c_end,
                        "hook_score": 60,
                        "rationale": "Evenly partitioned highlight segment from media.",
                        "layout_type": "solo",
                    }
                )
    return clips


# ---------------------------------------------------------------------------
# Sentence-boundary snapping
# ---------------------------------------------------------------------------


def snap_to_sentences(
    clips: List[Dict[str, Any]], transcript: Dict[str, Any], limit: int = 8
) -> List[Dict[str, Any]]:
    """Snap clip edges to complete sentences while keeping clips inside [20, 50]s."""
    segments = transcript.get("segments", []) or []
    if not segments:
        return clips
    starts = [float(s["start"]) for s in segments]
    ends = [float(s["end"]) for s in segments]
    video_end = ends[-1]

    def snap(value: float, candidates: List[float], allow_video_end: bool = False) -> float:
        best, best_delta = value, float("inf")
        for candidate in candidates:
            delta = abs(candidate - value)
            if delta < best_delta:
                best, best_delta = candidate, delta
        if allow_video_end and abs(video_end - value) < best_delta:
            best = video_end
        if best_delta > SNAP_WINDOW_SECONDS:
            return value  # no sentence boundary close enough: keep the model's cut
        return best

    snapped: List[Dict[str, Any]] = []
    for clip in sorted(clips, key=lambda c: float(c.get("start_time", 0))):
        raw_start, raw_end = float(clip["start_time"]), float(clip["end_time"])
        if raw_start >= video_end or raw_end <= 0:
            continue
        start = max(0.0, snap(raw_start, starts))
        end = min(video_end, snap(raw_end, ends, allow_video_end=True))

        if end - start > MAX_CLIP_SECONDS:
            valid_ends = [
                cand for cand in ends
                if start + MIN_CLIP_SECONDS <= cand <= min(video_end, start + MAX_CLIP_SECONDS)
            ]
            if valid_ends:
                end = max(valid_ends)
            else:
                end = min(video_end, snap(start + MAX_CLIP_SECONDS, ends, allow_video_end=True), start + MAX_CLIP_SECONDS)

        if end - start < MIN_CLIP_SECONDS:
            forward_ends = [
                cand for cand in ends
                if start + MIN_CLIP_SECONDS <= cand <= min(video_end, start + MAX_CLIP_SECONDS)
            ]
            if forward_ends:
                end = min(forward_ends)
            elif video_end - start >= MIN_CLIP_SECONDS:
                end = min(start + MIN_CLIP_SECONDS, video_end)
            elif video_end >= MIN_CLIP_SECONDS:
                backward_starts = [
                    cand for cand in starts
                    if max(0.0, end - MAX_CLIP_SECONDS) <= cand <= end - MIN_CLIP_SECONDS
                ]
                if backward_starts:
                    start = max(backward_starts)
                else:
                    start = max(0.0, end - MIN_CLIP_SECONDS)
            else:
                end = video_end

        start = round(max(0.0, start), 2)
        end = round(min(end, video_end, start + MAX_CLIP_SECONDS), 2)
        if end <= start:
            if video_end > start:
                end = round(video_end, 2)
            else:
                continue
        clip["start_time"] = start
        clip["end_time"] = end
        snapped.append(clip)

    # Deduplicate overlaps (keep the higher-scoring clip).
    final: List[Dict[str, Any]] = []
    for clip in sorted(snapped, key=lambda c: -int(c.get("hook_score", 0))):
        if any(
            float(clip["start_time"]) < other["end_time"] - 0.5
            and float(clip["end_time"]) > other["start_time"] + 0.5
            for other in final
        ):
            continue
        final.append(clip)
    return sorted(final, key=lambda c: float(c["start_time"]))[:limit]


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def detect_highlights(
    transcript: Dict[str, Any], progress_cb=None, target_count: Optional[int] = None,
    processing_mode: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Return 5-6 sentence-aligned clip proposals sorted chronologically."""
    mode = (processing_mode or config.get_setting("processing_mode", "offline") or "offline").strip().lower()
    if mode not in ("offline", "fast_cloud"):
        raise HighlightError("Unsupported processing mode for highlight detection.")
    count = int(target_count or config.get_setting("highlight_count", "6") or 6)
    count = max(3, min(8, count))
    prompt = (
        SYSTEM_PROMPT.format(min_s=int(MIN_CLIP_SECONDS), max_s=int(MAX_CLIP_SECONDS))
        + "\n\nVIDEO TRANSCRIPT:\n"
        + build_transcript_block(transcript)
        + f"\n\nReturn exactly {count} clips."
    )

    errors: List[str] = []
    clips: List[Dict[str, Any]] = []
    detection_provider = ""
    provider_labels = {
        "gemini": "Gemini AI (Cloud)",
        "groq": "Groq AI (Cloud)",
        "ollama": "Ollama (Local LLM)",
    }
    for provider, fn in (("gemini", _call_gemini), ("groq", _call_groq), ("ollama", _call_ollama)):
        if provider == "gemini" and (mode == "offline" or not config.has_setting("gemini_api_key")):
            continue
        if provider == "groq" and (mode == "offline" or not config.get_setting("groq_api_key")):
            continue
        if provider == "ollama" and mode == "offline" and not _ollama_is_local():
            if progress_cb:
                progress_cb("Offline mode: skipping remote Ollama; using local scoring", 0.5)
            continue
        try:
            if progress_cb:
                progress_cb(f"Analyzing transcript with {provider}", 0.5)
            raw = fn(prompt)
            parsed = _extract_json(raw)
            clips = snap_to_sentences(_normalize_candidates(parsed), transcript, limit=count)
            if not clips:
                raise HighlightError("Model returned no usable ranges within this video.")
            detection_provider = provider_labels[provider]
            break
        except HighlightError as exc:
            errors.append(f"{provider}: {exc}")
            logger.warning(
                "Highlight detection provider %s failed; falling back: %s",
                provider_labels[provider],
                exc,
            )
            continue

    if not clips:
        if progress_cb:
            progress_cb("AI providers unavailable, using local heuristic scoring", 0.5)
        raw_heuristics = _heuristic_clips(transcript, count)
        clips = snap_to_sentences(raw_heuristics, transcript, limit=count)
        if not clips:
            clips = raw_heuristics[:count]
        detection_provider = "Local Heuristic"

    for clip in clips:
        excerpt = clip_transcript_excerpt(transcript, float(clip["start_time"]), float(clip["end_time"]))
        fallback_title, fallback_desc = synthesize_clip_seo(
            clip.get("title", ""), clip.get("rationale", ""), excerpt
        )
        if not clip.get("seo_title"):
            clip["seo_title"] = fallback_title
        if not clip.get("seo_description"):
            clip["seo_description"] = fallback_desc
        clip["detection_provider"] = detection_provider
    return clips
