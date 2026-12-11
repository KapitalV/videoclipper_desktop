"""Hardware-accelerated FFmpeg render pipeline (Modules 2.1 + 4.5 + 8).

Responsibilities:
* URL ingestion (YouTube/Twitch) via embedded yt-dlp, including audio-only
  pre-analysis and padded 720p highlight slices.
* Media probing through the bundled ffprobe.
* Encoder capability probing: h264_qsv -> h264_nvenc -> libx264.
* 9:16 re-framing using face-tracker crop plans, compiled to piecewise-linear
  ffmpeg crop expressions (no external temp command files).
* Karaoke ASS burn-in via the `ass` filter (libass), executed with a working
  directory trick so Windows drive-letter colons never break the filtergraph.
* Frame-accurate progress reporting by parsing `-progress pipe:1`.
* 9:16 WebP thumbnail extraction.
"""
from __future__ import annotations

import base64
import copy
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import config
from services.face_tracker import SEAM_PX, build_offset_expression, series_to_pixels
from utils import ffmpeg_locator

ProgressCb = Optional[Callable[[str, float], None]]
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_encoder_lock = threading.Lock()
_encoder_cache: Dict[str, str] = {}
_YTDLP_INFO_CACHE_TTL_SECONDS = 1500.0
_info_cache_lock = threading.Lock()
_info_cache: Dict[Tuple[str, str, str], Tuple[float, Dict]] = {}
_UNCACHEABLE_INFO_KEYS = {
    "requested_downloads",
    "requested_formats",
    "requested_subtitles",
    "format",
    "format_id",
    "ext",
    "url",
    "_filename",
    "filename",
    "filepath",
    "cookiejar",
    "__postprocessors",
    "__files_to_merge",
    "__finaldir",
    "__real_download",
    "__write_download_archive",
    "__pending_error",
}


class RenderError(RuntimeError):
    pass


class _SilentYtDlpLogger:
    """Avoid invalid windowless console handles masking extractor errors."""

    def debug(self, _message: str) -> None:
        pass

    def warning(self, _message: str) -> None:
        pass

    def error(self, _message: str) -> None:
        pass


_YTDLP_LOGGER = _SilentYtDlpLogger()


def _youtube_auth_options() -> Dict:
    """Return in-memory browser-cookie settings without exporting cookies."""
    browser = config.get_setting("youtube_cookie_browser", "none").strip().lower()
    if browser not in {"firefox", "chrome", "edge"}:
        return {}
    profile = config.get_setting("youtube_cookie_profile", "").strip() or None
    return {"cookiesfrombrowser": (browser, profile, None, None)}


def _yt_dlp_js_runtimes() -> Dict[str, Dict]:
    if shutil.which("deno"):
        return {"deno": {}}
    if shutil.which("node"):
        return {"node": {}}
    return {}


def _yt_dlp_common_options() -> Dict:
    options: Dict = {
        "quiet": True,
        "no_warnings": True,
        "logger": _YTDLP_LOGGER,
        **_youtube_auth_options(),
    }
    js_runtimes = _yt_dlp_js_runtimes()
    if js_runtimes:
        options["js_runtimes"] = js_runtimes
    return options


def _info_cache_key(url: str) -> Tuple[str, str, str]:
    browser = config.get_setting("youtube_cookie_browser", "none").strip().lower()
    profile = config.get_setting("youtube_cookie_profile", "").strip()
    return (url.strip(), browser, profile)


def _clone_cacheable_info(info: Dict, ydl=None) -> Optional[Dict]:
    """Return a deep-copied yt-dlp metadata dict safe from _thread.lock objects."""
    if not isinstance(info, dict):
        return None
    candidate = info
    if ydl is not None and hasattr(ydl, "sanitize_info"):
        try:
            sanitized = ydl.sanitize_info(info, remove_private_keys=False)
            if isinstance(sanitized, dict):
                candidate = sanitized
        except Exception:
            candidate = info
    stripped = {
        key: value for key, value in candidate.items() if key not in _UNCACHEABLE_INFO_KEYS
    }
    try:
        return copy.deepcopy(stripped)
    except Exception:
        return None


def _get_cached_info(cache_key: Tuple[str, str, str]) -> Optional[Dict]:
    now = time.monotonic()
    with _info_cache_lock:
        entry = _info_cache.get(cache_key)
        if not entry:
            return None
        expires_at, info = entry
        if now >= expires_at:
            _info_cache.pop(cache_key, None)
            return None
        try:
            return copy.deepcopy(info)
        except Exception:
            _info_cache.pop(cache_key, None)
            return None


def _set_cached_info(cache_key: Tuple[str, str, str], info: Dict, ydl=None) -> None:
    cloned = _clone_cacheable_info(info, ydl=ydl)
    if cloned is None:
        return
    with _info_cache_lock:
        if len(_info_cache) > 16:
            _info_cache.clear()
        _info_cache[cache_key] = (
            time.monotonic() + _YTDLP_INFO_CACHE_TTL_SECONDS,
            cloned,
        )


def _clear_cached_info(cache_key: Tuple[str, str, str]) -> None:
    with _info_cache_lock:
        _info_cache.pop(cache_key, None)


def _extract_info_cached(ydl, url: str, *, download: bool) -> Dict:
    """Reuse an already-extracted yt-dlp info dictionary to skip repeat JS scrapes."""
    if not hasattr(ydl, "process_ie_result"):
        return ydl.extract_info(url, download=download)
    cache_key = _info_cache_key(url)
    cached = _get_cached_info(cache_key)
    if cached is not None:
        try:
            return ydl.process_ie_result(cached, download=download)
        except Exception:
            _clear_cached_info(cache_key)
    info = ydl.extract_info(url, download=download)
    if isinstance(info, dict):
        _set_cached_info(cache_key, info, ydl=ydl)
    return info


# ---------------------------------------------------------------------------
# URL ingestion (yt-dlp)
# ---------------------------------------------------------------------------


def download_url(
    url: str,
    dest_dir: Path,
    progress_cb: ProgressCb = None,
    max_height: int = 1080,
) -> str:
    """Download a complete YouTube/Twitch video with a height cap."""
    try:
        import yt_dlp
    except ImportError as exc:
        raise RenderError("yt-dlp is not available in this build.") from exc

    def hook(payload):
        if payload.get("status") == "downloading":
            total = payload.get("total_bytes") or payload.get("total_bytes_estimate") or 0
            done = payload.get("downloaded_bytes") or 0
            if progress_cb and total:
                progress_cb("Downloading video", 0.02 + 0.23 * done / total)
        elif payload.get("status") == "finished" and progress_cb:
            progress_cb("Download finished", 0.25)

    options = {
        **_yt_dlp_common_options(),
        "format": (
            f"bv*[height<={max_height}][ext=mp4]+ba[ext=m4a]/"
            f"b[height<={max_height}][ext=mp4]/bv*[height<={max_height}]+ba/b"
        ),
        "outtmpl": str(dest_dir / "source.%(ext)s"),
        # yt-dlp cannot discover our target-triple-named bundled executable
        # (ffmpeg-x86_64-pc-windows-msvc.exe) through PATH.  Giving it the
        # exact path also lets yt-dlp derive the matching ffprobe path.
        "ffmpeg_location": ffmpeg_locator.ffmpeg(),
        "merge_output_format": "mp4",
        "noplaylist": True,
        "concurrent_fragment_downloads": 8,
        "retries": 3,
        "progress_hooks": [hook],
    }
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = _extract_info_cached(ydl, url, download=True)
            filename = ydl.prepare_filename(info)
            path = Path(filename).with_suffix(".mp4")
            if path.exists():
                return str(path)
            found = list(dest_dir.glob("source.*"))
            if found:
                return str(found[0])
            raise RenderError("yt-dlp reported success but no media file was produced.")
    except RenderError:
        raise
    except Exception as exc:
        raise RenderError(f"URL ingestion failed: {exc}") from exc


def probe_url(url: str) -> Dict:
    """Read source metadata without downloading the complete video."""
    try:
        import yt_dlp
    except ImportError as exc:
        raise RenderError("yt-dlp is not available in this build.") from exc

    options = {
        **_yt_dlp_common_options(),
        "noplaylist": True,
        "skip_download": True,
    }
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = _extract_info_cached(ydl, url, download=False)
    except Exception as exc:
        raise RenderError(f"Could not inspect URL source: {exc}") from exc

    duration = float(info.get("duration") or 0.0)
    if duration <= 0:
        raise RenderError("URL source has no usable duration metadata.")
    return {
        "width": int(info.get("width") or 1280),
        "height": int(info.get("height") or 720),
        "fps": round(float(info.get("fps") or 30.0), 3),
        "duration": duration,
        "title": str(info.get("title") or ""),
    }


def download_audio_for_transcription(
    url: str,
    dest_dir: Path,
    progress_cb: ProgressCb = None,
) -> str:
    """Download only the source audio for fast-cloud transcription."""
    try:
        import yt_dlp
    except ImportError as exc:
        raise RenderError("yt-dlp is not available in this build.") from exc

    dest_dir.mkdir(parents=True, exist_ok=True)

    def hook(payload):
        if not progress_cb:
            return
        if payload.get("status") == "downloading":
            total = payload.get("total_bytes") or payload.get("total_bytes_estimate") or 0
            done = payload.get("downloaded_bytes") or 0
            if total:
                progress_cb("Downloading transcription audio", min(0.95, done / total))
        elif payload.get("status") == "finished":
            progress_cb("Transcription audio downloaded", 1.0)

    options = {
        **_yt_dlp_common_options(),
        "format": "ba[abr<=64]/ba[abr<=128]/ba/b",
        "outtmpl": str(dest_dir / "source-audio.%(ext)s"),
        "ffmpeg_location": ffmpeg_locator.ffmpeg(),
        "noplaylist": True,
        "concurrent_fragment_downloads": 8,
        "retries": 3,
        "progress_hooks": [hook],
    }
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = _extract_info_cached(ydl, url, download=True)
            filename = Path(ydl.prepare_filename(info))
        if filename.is_file():
            return str(filename)
        found = sorted(dest_dir.glob("source-audio.*"))
        if found:
            return str(found[0])
        raise RenderError("yt-dlp reported success but no transcription audio was produced.")
    except RenderError:
        raise
    except Exception as exc:
        raise RenderError(f"Audio-only URL ingestion failed: {exc}") from exc


def download_clip_section(
    youtube_url: str,
    start_sec: float,
    end_sec: float,
    output_path: Path,
    ffmpeg_path: str,
    progress_cb: ProgressCb = None,
) -> Tuple[str, float, float]:
    """Download one 720p range with three seconds of context on each side.

    Returns ``(path, padded_start, padded_end)`` so the pipeline can translate
    source-absolute highlight/subtitle times into slice-relative times.
    """
    try:
        import yt_dlp
        from yt_dlp.postprocessor.ffmpeg import FFmpegPostProcessor
        from yt_dlp.utils import download_range_func
    except ImportError as exc:
        raise RenderError("yt-dlp is not available in this build.") from exc

    start = max(0.0, float(start_sec) - 3.0)
    end = max(start + 0.5, float(end_sec) + 3.0)
    output_path = Path(output_path).with_suffix(".mp4")
    output_path.parent.mkdir(parents=True, exist_ok=True)

    if progress_cb:
        progress_cb(f"Downloading 720p section {start:.1f}s-{end:.1f}s", 0.0)

    def hook(payload):
        if not progress_cb:
            return
        if payload.get("status") == "downloading":
            total = payload.get("total_bytes") or payload.get("total_bytes_estimate") or 0
            done = payload.get("downloaded_bytes") or 0
            if total:
                progress_cb("Downloading 720p highlight section", min(0.95, done / total))
        elif payload.get("status") == "finished":
            progress_cb("Highlight section downloaded", 1.0)

    options = {
        **_yt_dlp_common_options(),
        "format": (
            "bv*[height<=720][vcodec^=avc1]+ba[ext=m4a]/"
            "bv*[height<=720]+ba/b[height<=720]/b"
        ),
        "outtmpl": str(output_path.with_suffix(".%(ext)s")),
        "ffmpeg_location": ffmpeg_path,
        "merge_output_format": "mp4",
        "download_ranges": download_range_func([], [(start, end)]),
        # The final renderer trims the padded local slice precisely; avoiding
        # force_keyframes_at_cuts prevents a redundant full slice re-encode.
        "force_keyframes_at_cuts": False,
        "noplaylist": True,
        "concurrent_fragment_downloads": 8,
        "retries": 3,
        "progress_hooks": [hook],
    }
    # yt-dlp's partial-download availability probe currently constructs an
    # FFmpegPostProcessor without the YoutubeDL instance, so its ordinary
    # ffmpeg_location option is not visible there. Bind the bundled, Tauri-
    # suffixed executable for this context as well as supplying the option.
    ffmpeg_token = FFmpegPostProcessor._ffmpeg_location.set(ffmpeg_path)
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = _extract_info_cached(ydl, youtube_url, download=True)
            prepared = Path(ydl.prepare_filename(info))
        candidates = [
            output_path,
            prepared.with_suffix(".mp4"),
            prepared,
            *sorted(output_path.parent.glob(f"{output_path.stem}.*")),
        ]
        resolved = next((candidate for candidate in candidates if candidate.is_file()), None)
        if resolved is None:
            raise RenderError("yt-dlp reported success but no highlight section was produced.")
        if progress_cb:
            progress_cb("Highlight section ready", 1.0)
        return str(resolved), start, end
    except RenderError:
        raise
    except Exception as exc:
        raise RenderError(f"Targeted section download failed: {exc}") from exc
    finally:
        FFmpegPostProcessor._ffmpeg_location.reset(ffmpeg_token)


def is_url(source: str) -> bool:
    return bool(re.match(r"^https?://", (source or "").strip(), re.IGNORECASE))


# ---------------------------------------------------------------------------
# Probing & encoders
# ---------------------------------------------------------------------------


def probe_video(path: str) -> Dict:
    command = [
        ffmpeg_locator.ffprobe(),
        "-v", "error",
        "-select_streams", "v:0",
        "-show_entries",
        "stream=width,height,r_frame_rate,duration:format=duration,size",
        "-of", "json",
        path,
    ]
    completed = subprocess.run(
        command, capture_output=True, text=True, timeout=60, creationflags=CREATE_NO_WINDOW
    )
    if completed.returncode != 0:
        raise RenderError(f"ffprobe failed on {path}: {completed.stderr.strip()[:300]}")
    data = json.loads(completed.stdout or "{}")
    streams = data.get("streams") or []
    if not streams:
        raise RenderError("No video stream found in the source media.")
    stream = streams[0]
    try:
        num, den = (stream.get("r_frame_rate") or "30/1").split("/")
        fps = float(num) / max(1.0, float(den))
    except (ValueError, ZeroDivisionError):
        fps = 30.0
    duration = float(data.get("format", {}).get("duration") or stream.get("duration") or 0.0)
    return {
        "width": int(stream.get("width", 1920)),
        "height": int(stream.get("height", 1080)),
        "fps": round(fps, 3),
        "duration": duration,
        "size": int(data.get("format", {}).get("size") or 0),
    }


def _encoder_supported(encoder: str) -> bool:
    """Dry-run one frame through the encoder to confirm hardware support."""
    command = [
        ffmpeg_locator.ffmpeg(),
        "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "nullsrc=s=128x128:d=0.1",
        "-frames:v", "1",
        "-c:v", encoder,
        "-f", "null", os.devnull,
    ]
    completed = subprocess.run(
        command, capture_output=True, text=True, timeout=30, creationflags=CREATE_NO_WINDOW
    )
    return completed.returncode == 0


def resolve_encoder(preferred: Optional[str] = None) -> str:
    """Return the best available H.264 encoder (cached process-wide)."""
    with _encoder_lock:
        choice = (preferred or config.get_setting("hw_encoder", "auto") or "auto").lower()
        if choice in _encoder_cache:
            return _encoder_cache[choice]
        if choice == "h264_nvenc":
            resolved = "h264_nvenc" if _encoder_supported("h264_nvenc") else "libx264"
        elif choice == "h264_qsv":
            resolved = "h264_qsv" if _encoder_supported("h264_qsv") else "libx264"
        elif choice in ("libx264", "cpu"):
            resolved = "libx264"
        else:  # auto: target Windows hardware is Intel UHD, so test QSV first.
            if _encoder_supported("h264_qsv"):
                resolved = "h264_qsv"
            elif _encoder_supported("h264_nvenc"):
                resolved = "h264_nvenc"
            else:
                resolved = "libx264"
        _encoder_cache[choice] = resolved
        return resolved


def encoder_args(encoder: str) -> List[str]:
    if encoder == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "23", "-b:v", "0"]
    if encoder == "h264_qsv":
        return ["-c:v", "h264_qsv", "-preset", "veryfast", "-global_quality", "25"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23"]


# ---------------------------------------------------------------------------
# Filtergraph construction
# ---------------------------------------------------------------------------


def _solo_filter(plan: Dict, ass_filename: str) -> Tuple[List[str], Tuple[int, int]]:
    """Crop, scale to the requested canvas, set SAR, and burn subtitles."""
    source_w = plan["source"]["w"]
    source_h = plan["source"]["h"]
    crop_w = plan["crop"]["w"]
    crop_h = plan["crop"]["h"]
    axis = plan["crop"].get("axis", "x")
    max_offset = max(0.0, (source_w if axis == "x" else source_h) - (crop_w if axis == "x" else crop_h))
    series = series_to_pixels(plan["solo"]["series"], source_w if axis == "x" else source_h,
                              crop_w if axis == "x" else crop_h)
    expr = build_offset_expression(series, max_offset)
    if axis == "x":
        crop = f"crop={crop_w:.0f}:{crop_h:.0f}:{expr}:0"
    else:
        crop = f"crop={crop_w:.0f}:{crop_h:.0f}:0:{expr}"
    out_size = config_render_size(plan)
    chain = [
        crop,
        f"scale={out_size[0]}:{out_size[1]}:flags=bilinear",
        "setsar=1",
        f"ass={ass_filename}:fontsdir=fonts",
    ]
    return chain, out_size


def config_render_size(plan: Optional[Dict] = None) -> Tuple[int, int]:
    """Return a safe even-sized output canvas from a crop plan."""
    output = (plan or {}).get("output", {})
    try:
        width = int(output.get("width", 1080))
        height = int(output.get("height", 1920))
    except (TypeError, ValueError):
        return 1080, 1920
    width = min(3840, max(320, width))
    height = min(3840, max(320, height))
    return width - (width % 2), height - (height % 2)


def _split_filter(plan: Dict, ass_filename: str) -> Tuple[List[str], Tuple[int, int]]:
    """Two speakers stacked vertically with a 120 px seam reserved for subtitles.

    [0:v]split=2[a][b];
    [a]crop=AW:AH:xA(t):0,scale=1080:900[ta];
    [b]crop=BW:BH:xB(t):0,scale=1080:900[tb];
    [ta]pad=1080:1920:0:0:black[top];
    [top][tb]overlay=0:1020[stacked];
    [stacked]setsar=1,ass=karaoke.ass
    """
    source_w = plan["source"]["w"]
    source_h = plan["source"]["h"]
    crop_w = plan["crop"]["w"]
    crop_h = plan["crop"]["h"]
    axis = plan["crop"].get("axis", "x")
    out_w, out_h = config_render_size(plan)
    seam_px = min(SEAM_PX, max(2, int(out_h * 0.0625)))
    half_h = (out_h - seam_px) // 2
    seam_y = half_h + seam_px

    def crop_for(series_key: str) -> str:
        source_size = source_w if axis == "x" else source_h
        crop_size = crop_w if axis == "x" else crop_h
        max_offset = max(0.0, source_size - crop_size)
        series = series_to_pixels(plan["split"][series_key], source_size, crop_size)
        expr = build_offset_expression(series, max_offset)
        if axis == "x":
            return f"crop={crop_w:.0f}:{crop_h:.0f}:{expr}:0"
        return f"crop={crop_w:.0f}:{crop_h:.0f}:0:{expr}"

    return [
        "[0:v]split=2[a][b];",
        f"[a]{crop_for('a')},scale={out_w}:{half_h}:flags=bilinear[ta];",
        f"[b]{crop_for('b')},scale={out_w}:{half_h}:flags=bilinear[tb];",
        f"[ta]pad={out_w}:{out_h}:0:0:black[top];",
        f"[top][tb]overlay=0:{seam_y}[stacked];",
        f"[stacked]setsar=1,ass={ass_filename}:fontsdir=fonts",
    ], (out_w, out_h)


def _clamp_region_pixels(region: Dict, source_w: float, source_h: float) -> Tuple[int, int, int, int]:
    """Clamp normalized {x, y, w, h} coordinates to even source pixel bounds."""
    sw = max(16, int(round(source_w)))
    sh = max(16, int(round(source_h)))
    nw = max(0.04, min(1.0, float((region or {}).get("w", 1.0))))
    nh = max(0.04, min(1.0, float((region or {}).get("h", 1.0))))
    nx = max(0.0, min(1.0 - nw, float((region or {}).get("x", 0.0))))
    ny = max(0.0, min(1.0 - nh, float((region or {}).get("y", 0.0))))

    cw = max(16, min(sw, int(round(nw * sw))))
    ch = max(16, min(sh, int(round(nh * sh))))
    cw -= cw % 2
    ch -= ch % 2
    cw = max(16, cw)
    ch = max(16, ch)

    cx = max(0, min(sw - cw, int(round(nx * sw))))
    cy = max(0, min(sh - ch, int(round(ny * sh))))
    cx -= cx % 2
    cy -= cy % 2
    return cx, cy, cw, ch


def _build_zone_filter_parts(
    in_label: str,
    tag: str,
    out_label: str,
    region: Dict,
    source_w: float,
    source_h: float,
    zone_w: int,
    zone_h: int,
) -> List[str]:
    """Build crop + resize filter segments for one region with cover/contain/stretch fit."""
    cx, cy, cw, ch = _clamp_region_pixels(region, source_w, source_h)
    fit = str((region or {}).get("fit", "cover") or "cover").lower()
    crop_expr = f"crop={cw}:{ch}:{cx}:{cy}"

    if fit == "stretch":
        return [f"{in_label}{crop_expr},scale={zone_w}:{zone_h}:flags=bilinear,setsar=1{out_label};"]
    if fit == "contain_black":
        return [
            f"{in_label}{crop_expr},"
            f"scale={zone_w}:{zone_h}:force_original_aspect_ratio=decrease:flags=bilinear,"
            f"pad={zone_w}:{zone_h}:(ow-iw)/2:(oh-ih)/2:black,setsar=1{out_label};"
        ]
    if fit == "contain_blur":
        return [
            f"{in_label}{crop_expr},split=2[{tag}_bgin][{tag}_fgin];",
            f"[{tag}_bgin]scale={zone_w}:{zone_h}:force_original_aspect_ratio=increase:flags=bilinear,"
            f"crop={zone_w}:{zone_h},gblur=sigma=24,setsar=1[{tag}_bg];",
            f"[{tag}_fgin]scale={zone_w}:{zone_h}:force_original_aspect_ratio=decrease:flags=bilinear,"
            f"setsar=1[{tag}_fg];",
            f"[{tag}_bg][{tag}_fg]overlay=(W-w)/2:(H-h)/2,setsar=1{out_label};",
        ]
    return [
        f"{in_label}{crop_expr},"
        f"scale={zone_w}:{zone_h}:force_original_aspect_ratio=increase:flags=bilinear,"
        f"crop={zone_w}:{zone_h},setsar=1{out_label};"
    ]


def _gaming_split_filter(plan: Dict, ass_filename: str) -> Tuple[List[str], Tuple[int, int]]:
    """Stack two customizable crop zones (facecam + zoomed-out 16:9 gameplay)."""
    source_w = float(plan["source"]["w"])
    source_h = float(plan["source"]["h"])
    out_w, out_h = config_render_size(plan)
    gaming = plan.get("gaming") or {}
    split_ratio = max(0.25, min(0.75, float(gaming.get("split_ratio", 0.5))))
    top_h = int(round(out_h * split_ratio))
    top_h = max(64, min(out_h - 64, top_h - (top_h % 2)))
    bottom_h = out_h - top_h
    bottom_h -= bottom_h % 2
    if top_h + bottom_h < out_h:
        top_h += out_h - (top_h + bottom_h)

    facecam_region = gaming.get("facecam") or {"x": 0.02, "y": 0.62, "w": 0.28, "h": 0.34, "fit": "cover"}
    gameplay_region = gaming.get("gameplay") or {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0, "fit": "contain_blur"}
    facecam_pos = str(gaming.get("facecam_position", "top") or "top").lower()
    if facecam_pos == "bottom":
        top_region, bottom_region = gameplay_region, facecam_region
    else:
        top_region, bottom_region = facecam_region, gameplay_region

    parts: List[str] = ["[0:v]split=2[gs_top_src][gs_bot_src];"]
    parts.extend(
        _build_zone_filter_parts("[gs_top_src]", "topz", "[gs_top]", top_region, source_w, source_h, out_w, top_h)
    )
    parts.extend(
        _build_zone_filter_parts("[gs_bot_src]", "botz", "[gs_bot]", bottom_region, source_w, source_h, out_w, bottom_h)
    )
    parts.append("[gs_top][gs_bot]vstack=inputs=2[stacked];")
    parts.append(f"[stacked]setsar=1,ass={ass_filename}:fontsdir=fonts")
    return parts, (out_w, out_h)


def _static_crop_filter(plan: Dict, ass_filename: str) -> Tuple[List[str], Tuple[int, int]]:
    """Render one static normalized focus region with optional cover/contain/stretch fit."""
    source_w = float(plan["source"]["w"])
    source_h = float(plan["source"]["h"])
    out_w, out_h = config_render_size(plan)
    region = plan.get("region") or {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0, "fit": "cover"}
    parts = _build_zone_filter_parts("[0:v]", "st", "[st_out]", region, source_w, source_h, out_w, out_h)
    parts.append(f"[st_out]setsar=1,ass={ass_filename}:fontsdir=fonts")
    return parts, (out_w, out_h)


def build_filter_complex(plan: Dict, ass_filename: str) -> Tuple[str, Tuple[int, int]]:
    """Dispatch to solo/split/gaming_split/static_crop filtergraph and join into one string."""
    layout = plan.get("layout")
    if layout == "gaming_split":
        if not isinstance(plan.get("gaming"), dict):
            raise RenderError("Invalid gaming_split crop plan: zone settings are missing.")
        parts, size = _gaming_split_filter(plan, ass_filename)
        return "".join(parts), size
    if layout == "static_crop":
        parts, size = _static_crop_filter(plan, ass_filename)
        return "".join(parts), size
    if layout == "split":
        split = plan.get("split")
        if not isinstance(split, dict) or not split.get("a") or not split.get("b"):
            raise RenderError("Invalid split crop plan: tracked speaker series are missing.")
        parts, size = _split_filter(plan, ass_filename)
        return "".join(parts), size
    else:
        solo = plan.get("solo")
        if not isinstance(solo, dict) or not solo.get("series"):
            raise RenderError("Invalid solo crop plan: primary face tracking series is missing.")
        parts, size = _solo_filter(plan, ass_filename)
        return ",".join(parts), size


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def _run_ffmpeg_render(
    video_path: str,
    output_path: Path,
    filter_complex: str,
    chosen_encoder: str,
    start: float,
    duration: float,
    ass_dir: Path,
    progress_cb: ProgressCb = None,
) -> Path:
    """Execute one ffmpeg crop + ASS subtitle burn-in pass."""
    command = [
        ffmpeg_locator.ffmpeg(),
        "-hide_banner", "-loglevel", "error", "-y",
        "-ss", f"{start:.3f}",
        "-t", f"{duration:.3f}",
        "-i", str(video_path),
        "-filter_complex", filter_complex,
        *encoder_args(chosen_encoder),
        "-t", f"{duration:.3f}",
        "-r", "30",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-ar", "48000",
        "-movflags", "+faststart",
        "-progress", "pipe:1", "-nostats",
        str(output_path),
    ]

    if progress_cb:
        progress_cb(f"Rendering with {chosen_encoder}", 0.0)

    process = subprocess.Popen(
        command,
        cwd=str(ass_dir),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        creationflags=CREATE_NO_WINDOW,
    )
    stderr_lines: List[str] = []

    def _drain_stderr() -> None:
        try:
            if process.stderr:
                for err_line in process.stderr:
                    stderr_lines.append(err_line)
        except Exception:
            pass

    stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
    stderr_thread.start()

    try:
        if process.stdout:
            for line in process.stdout:
                line = line.strip()
                if line.startswith("out_time_ms=") or line.startswith("out_time_us="):
                    try:
                        micros = int(line.split("=", 1)[1])
                    except ValueError:
                        continue
                    # ffmpeg -progress reports microseconds despite the _ms suffix.
                    fraction = min(1.0, max(0.0, (micros / 1_000_000) / duration))
                    if progress_cb:
                        progress_cb(f"Rendering with {chosen_encoder}", fraction)
        returncode = process.wait(timeout=180)
        stderr_thread.join(timeout=2.0)
        stderr_text = "".join(stderr_lines)
    except subprocess.TimeoutExpired as exc:
        process.kill()
        raise RenderError("ffmpeg timed out during render.") from exc
    finally:
        if process.stdout:
            try:
                process.stdout.close()
            except Exception:
                pass
        if process.stderr:
            try:
                process.stderr.close()
            except Exception:
                pass

    if returncode != 0 or not output_path.exists() or output_path.stat().st_size == 0:
        if output_path.exists() and output_path.stat().st_size == 0:
            try:
                output_path.unlink()
            except OSError:
                pass
        raise RenderError(f"ffmpeg render failed (code {returncode}): {(stderr_text or '').strip()[:600]}")
    if progress_cb:
        progress_cb(f"Rendering with {chosen_encoder}", 1.0)
    return output_path


def render_clip(
    video_path: str,
    output_path: Path,
    crop_plan: Dict,
    ass_path: Path,
    clip_start: float,
    clip_duration: float,
    progress_cb: ProgressCb = None,
    encoder: Optional[str] = None,
) -> Path:
    """Render one clip to the crop plan's requested output dimensions.

    Input seeking (`-ss` before `-i`) resets timestamps to 0, which is exactly
    what the clip-relative crop expressions and karaoke ASS timings expect.
    The ffmpeg process runs with cwd=ass_path.parent so the `ass` filter can
    reference the subtitle file by bare filename (avoids Windows `C\\:` escaping).
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    (ass_path.parent / "fonts").mkdir(parents=True, exist_ok=True)
    chosen_encoder = resolve_encoder(encoder)
    filter_complex, (_out_w, _out_h) = build_filter_complex(crop_plan, ass_path.name)
    start = max(0.0, float(clip_start))
    duration = max(0.5, float(clip_duration))

    try:
        return _run_ffmpeg_render(
            video_path, output_path, filter_complex, chosen_encoder,
            start, duration, ass_path.parent, progress_cb=progress_cb,
        )
    except RenderError:
        auto_requested = (encoder or config.get_setting("hw_encoder", "auto") or "auto").lower() == "auto"
        if chosen_encoder != "libx264" and auto_requested:
            return _run_ffmpeg_render(
                video_path, output_path, filter_complex, "libx264",
                start, duration, ass_path.parent, progress_cb=progress_cb,
            )
        raise


def extract_thumbnail(
    video_path: str,
    out_path: Path,
    at_seconds: float = 1.0,
    output_size: Tuple[int, int] = (1080, 1920),
) -> Path:
    """Create a format-aware WebP poster frame for clip cards and history."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_w, out_h = output_size
    thumb_w = min(640, max(240, int(out_w / max(1, out_h) * 640)))
    thumb_h = min(640, max(240, int(out_h / max(1, out_w) * 640)))
    if out_h >= out_w:
        thumb_h = 640
        thumb_w = max(240, int(640 * out_w / max(1, out_h)))
    else:
        thumb_w = 640
        thumb_h = max(240, int(640 * out_h / max(1, out_w)))
    thumb_w -= thumb_w % 2
    thumb_h -= thumb_h % 2
    command = [
        ffmpeg_locator.ffmpeg(),
        "-hide_banner", "-loglevel", "error", "-y",
        "-ss", f"{max(0.0, at_seconds):.3f}",
        "-i", video_path,
        "-frames:v", "1",
        "-vf", f"scale={thumb_w}:{thumb_h}:force_original_aspect_ratio=increase,crop={thumb_w}:{thumb_h}",
        out_path,
    ]
    completed = subprocess.run(
        command, capture_output=True, text=True, timeout=60, creationflags=CREATE_NO_WINDOW
    )
    if completed.returncode != 0 or not out_path.exists():
        raise RenderError(f"Thumbnail extraction failed: {completed.stderr.strip()[:300]}")
    return out_path


def extract_preview_frame(source_type: str, source_value: str, at_seconds: float = 5.0) -> Dict:
    """Grab one fast JPEG frame (as data URL) for live crop calibration in Demo Studio."""
    at = max(0.0, float(at_seconds))
    ffmpeg = ffmpeg_locator.ffmpeg()

    if source_type == "file":
        path = Path(source_value)
        if not path.is_file():
            raise RenderError(f"Source file not found: {source_value}")
        meta = probe_video(str(path))
        duration = float(meta.get("duration") or 0.0)
        seek_at = min(at, max(0.0, duration - 0.25)) if duration > 0.3 else 0.0
        command = [
            ffmpeg,
            "-hide_banner", "-loglevel", "error",
            "-ss", f"{seek_at:.3f}",
            "-i", str(path),
            "-frames:v", "1",
            "-vf", "scale='min(960,iw)':-2",
            "-f", "image2pipe", "-vcodec", "mjpeg", "-q:v", "4",
            "pipe:1",
        ]
        completed = subprocess.run(
            command, capture_output=True, timeout=30, creationflags=CREATE_NO_WINDOW
        )
        if completed.returncode != 0 or not completed.stdout:
            detail = (completed.stderr or b"").decode("utf-8", "ignore").strip()[:240]
            raise RenderError(f"Could not extract preview frame: {detail}")
        b64 = base64.b64encode(completed.stdout).decode("ascii")
        return {
            "image_data_url": f"data:image/jpeg;base64,{b64}",
            "width": int(meta["width"]),
            "height": int(meta["height"]),
            "duration": duration,
        }

    # URL source: resolve direct stream URL via cached yt-dlp and grab 1 frame (or thumbnail fallback).
    try:
        import yt_dlp
    except ImportError as exc:
        raise RenderError("yt-dlp is not available in this build.") from exc

    options = {
        **_yt_dlp_common_options(),
        "format": "bv*[height<=720][ext=mp4]/b[height<=720]/b",
        "noplaylist": True,
        "skip_download": True,
    }
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = _extract_info_cached(ydl, source_value, download=False)
    except Exception as exc:
        raise RenderError(f"Could not inspect URL for preview: {exc}") from exc

    width = int(info.get("width") or 1280)
    height = int(info.get("height") or 720)
    duration = float(info.get("duration") or 0.0)
    seek_at = min(at, max(0.0, duration - 0.5)) if duration > 1.0 else at
    stream_url = str(info.get("url") or "")
    image_bytes: Optional[bytes] = None
    if stream_url:
        cmd = [
            ffmpeg,
            "-hide_banner", "-loglevel", "error",
            "-ss", f"{seek_at:.3f}",
            "-i", stream_url,
            "-frames:v", "1",
            "-vf", "scale='min(960,iw)':-2",
            "-f", "image2pipe", "-vcodec", "mjpeg", "-q:v", "4",
            "pipe:1",
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=25, creationflags=CREATE_NO_WINDOW)
            if proc.returncode == 0 and proc.stdout:
                image_bytes = proc.stdout
        except subprocess.TimeoutExpired:
            image_bytes = None

    if not image_bytes:
        thumb_url = str(info.get("thumbnail") or "")
        if thumb_url:
            try:
                import urllib.request

                req = urllib.request.Request(thumb_url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=15) as resp:
                    image_bytes = resp.read()
            except Exception:
                image_bytes = None

    if not image_bytes:
        raise RenderError("Could not load preview frame from this URL.")

    b64 = base64.b64encode(image_bytes).decode("ascii")
    return {
        "image_data_url": f"data:image/jpeg;base64,{b64}",
        "width": width,
        "height": height,
        "duration": duration,
    }


def extract_audio_full(video_path: str, out_path: Path, sample_rate: int = 48000) -> Path:
    """Stereo master audio used as the ducked background bed in dubbing."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    command = [
        ffmpeg_locator.ffmpeg(),
        "-hide_banner", "-loglevel", "error", "-y",
        "-i", video_path,
        "-vn",
        "-ac", "2", "-ar", str(sample_rate),
        "-c:a", "pcm_s16le",
        out_path,
    ]
    completed = subprocess.run(
        command, capture_output=True, text=True, timeout=600, creationflags=CREATE_NO_WINDOW
    )
    if completed.returncode != 0 or not out_path.exists():
        raise RenderError(f"Audio extraction failed: {completed.stderr.strip()[:300]}")
    return out_path


_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_RESERVED_WINDOWS_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def sanitize_clip_filename(title: str, fallback: str = "clip") -> str:
    """Return a Windows-safe MP4 filename derived from the clip title."""
    cleaned = _INVALID_FILENAME_CHARS.sub(" ", str(title or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        cleaned = (
            re.sub(r"\s+", " ", _INVALID_FILENAME_CHARS.sub("_", str(fallback or "clip"))).strip(" .")
            or "clip"
        )
    if len(cleaned) > 120:
        cleaned = cleaned[:120].rstrip(" .") or "clip"
    if cleaned.upper() in _RESERVED_WINDOWS_NAMES:
        cleaned = f"{cleaned}_clip"
    return f"{cleaned}.mp4"


def resolve_clip_output_path(
    output_dir: Path,
    title: str,
    clip_id: str,
    existing_path: Optional[str] = None,
    reserved_paths: Optional[set] = None,
) -> Path:
    """Resolve `<output_dir>/<title>.mp4`, avoiding collisions across clips."""
    output_dir.mkdir(parents=True, exist_ok=True)
    filename = sanitize_clip_filename(title, fallback=f"clip_{clip_id[:8]}")
    stem = Path(filename).stem
    existing = Path(existing_path) if existing_path else None
    existing_resolved = existing.resolve() if existing else None

    for counter in range(1, 1000):
        candidate_name = filename if counter == 1 else f"{stem} ({counter}).mp4"
        candidate = output_dir / candidate_name
        resolved = candidate.resolve()
        key = str(resolved).lower()
        if reserved_paths is not None and key in reserved_paths:
            continue
        if candidate.exists() and (existing_resolved is None or resolved != existing_resolved):
            continue
        if reserved_paths is not None:
            reserved_paths.add(key)
        return candidate

    fallback = output_dir / f"{stem}_{clip_id[:8]}.mp4"
    if reserved_paths is not None:
        reserved_paths.add(str(fallback.resolve()).lower())
    return fallback
