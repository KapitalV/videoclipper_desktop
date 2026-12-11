"""Smart face tracking & dynamic 9:16 re-framing (Module 3).

Streams 320x180 RGB frames at 2 FPS from bundled FFmpeg directly into
MediaPipe Face Detection, then pans the 9:16 crop window with an Exponential
Moving Average filter (alpha = 0.08) so movement is fluid and never shaky.

Dual-speaker split layout: when two faces persist across consecutive scenes
(> 3 s), the 9:16 frame is partitioned vertically — Speaker A on the top half,
Speaker B on the bottom half, with a 120 px seam reserved for karaoke
subtitles.

Output is a serialisable "crop plan" consumed by video_renderer:
    {"layout": "solo"|"split", "source": {"w","h"}, "target": {"w","h"},
     "crop": {"w","h"}, "solo": {"x": [[t, px], ...]},
     "split": {"a": {"x": [...]}, "b": {"x": [...]}}}

Times are relative to the clip start (ffmpeg `-ss` resets timestamps to 0).
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
from typing import Any, BinaryIO, Callable, Dict, List, Optional, Tuple

import config
from utils import ffmpeg_locator

SAMPLE_FPS = 2.0
EMA_ALPHA = 0.08
SEAM_PX = 120
SPLIT_MIN_SECONDS = 3.0
SPLIT_MIN_RATIO = 0.55        # fraction of clip duration where two faces coexist
ANALYSIS_WIDTH = 320
ANALYSIS_HEIGHT = 180
FRAME_BYTES = ANALYSIS_WIDTH * ANALYSIS_HEIGHT * 3

ProgressCb = Optional[Callable[[str, float], None]]


class FaceTrackerError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# In-memory frame sampling
# ---------------------------------------------------------------------------


def _read_exact(stream: BinaryIO, size: int) -> bytes:
    """Read one raw frame even when the pipe returns partial buffers."""
    chunks: List[bytes] = []
    remaining = size
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


_geometry_cache_lock = threading.Lock()
_geometry_cache: Dict[Tuple[str, int, int], Tuple[int, int]] = {}


def _probe_source_geometry(video_path: str) -> Tuple[int, int]:
    cache_key: Optional[Tuple[str, int, int]] = None
    try:
        st = os.stat(video_path)
        cache_key = (os.path.abspath(video_path), int(st.st_mtime_ns), int(st.st_size))
        with _geometry_cache_lock:
            cached = _geometry_cache.get(cache_key)
            if cached is not None:
                return cached
    except OSError:
        cache_key = None

    command = [
        ffmpeg_locator.ffprobe(),
        "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=width,height",
        "-of", "json",
        video_path,
    ]
    completed = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if completed.returncode != 0:
        raise FaceTrackerError(f"Video probe failed: {completed.stderr.strip()[:300]}")
    try:
        stream = (json.loads(completed.stdout or "{}").get("streams") or [])[0]
        width = int(stream["width"])
        height = int(stream["height"])
    except (IndexError, KeyError, TypeError, ValueError) as exc:
        raise FaceTrackerError("Could not determine source video geometry.") from exc
    if width <= 0 or height <= 0:
        raise FaceTrackerError("Source video has invalid geometry.")
    if cache_key is not None:
        with _geometry_cache_lock:
            if len(_geometry_cache) > 32:
                _geometry_cache.clear()
            _geometry_cache[cache_key] = (width, height)
    return width, height


def track_speaker_coordinates_stream(
    video_path: str,
    start_sec: float,
    duration_sec: float,
    ffmpeg_bin: str,
    progress_cb: ProgressCb = None,
) -> List[Tuple[float, Optional[Tuple], Optional[Tuple]]]:
    """Detect up to two faces per frame without writing image files to disk."""
    scale_filter = f"fps={SAMPLE_FPS},scale={ANALYSIS_WIDTH}:{ANALYSIS_HEIGHT}"
    command = [
        ffmpeg_bin,
        "-hide_banner", "-loglevel", "error",
        "-ss", f"{max(0.0, start_sec):.3f}",
        "-t", f"{max(0.5, duration_sec):.3f}",
        "-i", video_path,
        "-an",
        "-vf", scale_filter,
        "-pix_fmt", "rgb24",
        "-f", "rawvideo",
        "pipe:1",
    ]
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=FRAME_BYTES * 2,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    detections: List[Tuple[float, Optional[Tuple], Optional[Tuple]]] = []
    stderr_text = ""
    try:
        if process.stdout is None:
            raise FaceTrackerError("FFmpeg rawvideo pipe was not created.")
        frame_index = 0
        while True:
            raw = _read_exact(process.stdout, FRAME_BYTES)
            if not raw:
                break
            if len(raw) != FRAME_BYTES:
                raise FaceTrackerError("FFmpeg returned a truncated rawvideo frame.")

            import numpy as np

            rgb_frame = np.frombuffer(raw, dtype=np.uint8).reshape(
                (ANALYSIS_HEIGHT, ANALYSIS_WIDTH, 3)
            )
            boxes = _detect_mediapipe_rgb(rgb_frame)
            ranked = sorted(boxes, key=_face_score, reverse=True)
            primary = (ranked[0][0], ranked[0][1]) if ranked else None
            secondary = (ranked[1][0], ranked[1][1]) if len(ranked) > 1 else None
            relative_time = round(frame_index / SAMPLE_FPS, 3)
            detections.append((relative_time, primary, secondary))
            frame_index += 1
            if progress_cb and frame_index % 10 == 0:
                expected = max(1.0, duration_sec * SAMPLE_FPS)
                progress_cb("Tracking faces in memory", min(0.95, frame_index / expected))

        if process.stderr is not None:
            stderr_text = process.stderr.read().decode("utf-8", errors="replace")
        returncode = process.wait(timeout=30)
        if returncode != 0:
            raise FaceTrackerError(f"Raw frame streaming failed: {stderr_text.strip()[:300]}")
        if not detections:
            raise FaceTrackerError("No raw frames were produced for face tracking.")
        return detections
    finally:
        if process.stdout is not None:
            process.stdout.close()
        if process.stderr is not None:
            process.stderr.close()
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


# ---------------------------------------------------------------------------
# Detection backends
# ---------------------------------------------------------------------------

_detector_local = threading.local()
_detector_lock = threading.Lock()
_all_detectors: List[Any] = []
_availability_cache: Optional[Dict[str, object]] = None


def _get_mediapipe():
    detector = getattr(_detector_local, "face_detection", None)
    if detector is None:
        import mediapipe as mp

        detector = mp.solutions.face_detection.FaceDetection(
            model_selection=1, min_detection_confidence=0.5
        )
        _detector_local.face_detection = detector
        with _detector_lock:
            _all_detectors.append(detector)
    return detector


def availability(refresh: bool = False) -> Dict[str, object]:
    """Initialize the packaged detector once and expose a useful health result."""
    global _availability_cache
    if _availability_cache is not None and not refresh:
        return dict(_availability_cache)
    try:
        import mediapipe as mp

        _get_mediapipe()
        _availability_cache = {
            "available": True,
            "provider": "MediaPipe Face Detection",
            "version": getattr(mp, "__version__", "unknown"),
            "error": "",
        }
    except Exception as exc:
        _availability_cache = {
            "available": False,
            "provider": "MediaPipe Face Detection",
            "version": "",
            "error": f"{type(exc).__name__}: {exc}",
        }
    return dict(_availability_cache)


def _detect_mediapipe(bgr_image) -> List[Tuple[float, float, float, float]]:
    """Returns [(cx, cy, w, h)] in normalized [0..1] coordinates."""
    import cv2

    rgb = cv2.cvtColor(bgr_image, cv2.COLOR_BGR2RGB)
    return _detect_mediapipe_rgb(rgb)


def _detect_mediapipe_rgb(rgb_image) -> List[Tuple[float, float, float, float]]:
    """Run MediaPipe directly on an RGB NumPy frame from FFmpeg."""
    detector = _get_mediapipe()
    result = detector.process(rgb_image)
    boxes: List[Tuple[float, float, float, float]] = []
    if result and result.detections:
        for det in result.detections:
            box = det.location_data.relative_bounding_box
            cx = box.xmin + box.width / 2.0
            cy = box.ymin + box.height / 2.0
            boxes.append((cx, cy, box.width, box.height))
    return boxes


def _detect_yolo(bgr_image) -> List[Tuple[float, float, float, float]]:
    """Optional YOLOv8 person/face fusion; silently skips when unavailable."""
    try:
        from ultralytics import YOLO  # type: ignore

        if not hasattr(_detect_yolo, "_model"):
            _detect_yolo._model = YOLO("yolov8n.pt")  # type: ignore[attr-defined]
        results = _detect_yolo._model.predict(  # type: ignore[attr-defined]
            bgr_image, verbose=False, classes=[0], conf=0.4
        )
        boxes = []
        for res in results:
            for xywh in res.boxes.xywh.tolist():
                cx, cy, w, h = xywh
                boxes.append((cx / bgr_image.shape[1], cy / bgr_image.shape[0],
                              w / bgr_image.shape[1], h / bgr_image.shape[0]))
        return boxes
    except Exception:
        return []


def detect_faces(frame) -> List[Tuple[float, float, float, float]]:
    """Union of MediaPipe + YOLOv8 detections (YOLO adds full-body context)."""
    boxes = _detect_mediapipe(frame)
    if not boxes:
        boxes = _detect_yolo(frame)
    return boxes


# ---------------------------------------------------------------------------
# Tracking core
# ---------------------------------------------------------------------------


def _face_score(box: Tuple[float, float, float, float]) -> float:
    return box[2] * box[3]  # area: bigger face = primary speaker


def _ema_smooth(samples: List[Tuple[float, Optional[float]]], fallback: float) -> List[Tuple[float, float]]:
    """Exponential moving average with alpha = EMA_ALPHA, seeded on first hit."""
    smoothed: List[Tuple[float, float]] = []
    value: Optional[float] = None
    for t, sample in samples:
        if sample is None:
            value = fallback if value is None else value
            smoothed.append((t, round(value, 2)))
            continue
        value = sample if value is None else (EMA_ALPHA * sample + (1.0 - EMA_ALPHA) * value)
        smoothed.append((t, round(value, 2)))
    return smoothed


def _build_split_plan(
    detections: List[Tuple[float, Optional[Tuple], Optional[Tuple]]], duration: float
) -> bool:
    """True when two speakers coexist for > SPLIT_MIN_SECONDS across >SPLIT_MIN_RATIO."""
    if duration < SPLIT_MIN_SECONDS * 2:
        return False
    both = sum(1 for _, a, b in detections if a is not None and b is not None)
    return (both / SAMPLE_FPS) > SPLIT_MIN_SECONDS and (both / max(1, len(detections))) > SPLIT_MIN_RATIO


def track_clip(
    video_path: str,
    start: float,
    end: float,
    progress_cb: ProgressCb = None,
    target_aspect: float = 9.0 / 16.0,
    output_size: Tuple[int, int] = (1080, 1920),
) -> Dict:
    """Compute the crop plan for one clip window. Times returned are clip-relative."""
    duration = max(1.0, float(end) - float(start))
    config.ensure_dirs()
    if progress_cb:
        progress_cb(f"Streaming RGB frames at {SAMPLE_FPS:.0f} FPS", 0.05)
    source_w, source_h = _probe_source_geometry(video_path)
    detections = track_speaker_coordinates_stream(
        video_path,
        start,
        duration,
        ffmpeg_locator.ffmpeg(),
        progress_cb=progress_cb,
    )

    # --- Source geometry -> requested output crop window ------------------
    try:
        source_aspect = source_w / max(1, source_h)
        target_aspect = max(0.1, float(target_aspect))

        split = _build_split_plan(detections, duration)

        if split:
            # Each speaker fills half of the selected canvas with a small seam.
            out_w, out_h = output_size
            seam_px = min(SEAM_PX, max(2, int(out_h * 0.0625)))
            half_h = max(2, (out_h - seam_px) // 2)
            half_aspect = out_w / half_h
            if source_aspect > half_aspect:
                crop_h = float(source_h)
                crop_w = min(float(source_w), crop_h * half_aspect)
                axis = "x"
            else:
                crop_w = float(source_w)
                crop_h = min(float(source_h), crop_w / half_aspect)
                axis = "y"

            coordinate = 0 if axis == "x" else 1
            a_samples = [(t, a[coordinate] if a else None) for t, a, _ in detections]
            b_samples = [(t, b[coordinate] if b else None) for t, _, b in detections]
            a_fallback = next((value for _, value in a_samples if value is not None), 0.5)
            b_fallback = next((value for _, value in b_samples if value is not None), 0.5)
            a_smooth = _ema_smooth(a_samples, fallback=a_fallback)
            b_smooth = _ema_smooth(b_samples, fallback=b_fallback)

            plan = {
                "layout": "split",
                "source": {"w": source_w, "h": source_h},
                "crop": {"w": crop_w, "h": crop_h, "axis": axis},
                "split": {"a": _to_axis_series(a_smooth, axis), "b": _to_axis_series(b_smooth, axis)},
            }
        else:
            if source_aspect > target_aspect:
                crop_h = float(source_h)
                crop_w = min(float(source_w), crop_h * target_aspect)
                axis = "x"
            else:
                crop_w = float(source_w)
                crop_h = min(float(source_h), crop_w / target_aspect)
                axis = "y"
            samples: List[Tuple[float, Optional[float]]] = []
            for t, a, b in detections:
                primary = a or b
                if primary is not None:
                    samples.append((t, primary[0 if axis == "x" else 1]))
                else:
                    samples.append((t, None))
            center = 0.5 if axis == "x" else 0.45  # slight headroom for lower-third text
            smooth = _ema_smooth(samples, fallback=center)
            plan = {
                "layout": "solo",
                "source": {"w": source_w, "h": source_h},
                "crop": {"w": crop_w, "h": crop_h, "axis": axis},
                "solo": {"series": _to_axis_series(smooth, axis)},
            }

        if progress_cb:
            progress_cb("Crop plan ready", 1.0)
        return plan
    except (IndexError, TypeError, ValueError) as exc:
        raise FaceTrackerError(f"Could not build face-tracking crop plan: {exc}") from exc


def _to_axis_series(smoothed: List[Tuple[float, float]], axis: str) -> List[List[float]]:
    """Normalized centers -> absolute keyframe offsets in source pixels."""
    return [[t, round(v, 4)] for t, v in smoothed]


def series_to_pixels(series: List[List[float]], source_size: int, crop_size: float) -> List[Tuple[float, float]]:
    """Convert normalized [0..1] center positions to clamped crop origins."""
    max_offset = max(0.0, source_size - crop_size)
    out: List[Tuple[float, float]] = []
    for t, v in series:
        origin = (v * source_size) - (crop_size / 2.0)
        origin = max(0.0, min(max_offset, origin))
        out.append((t, round(origin, 1)))
    return out


# ---------------------------------------------------------------------------
# ffmpeg expression compilation (piecewise-linear pan)
# ---------------------------------------------------------------------------


def _esc(value: str) -> str:
    return value.replace(",", "\\,")


def build_offset_expression(
    keyframes: List[Tuple[float, float]], max_offset: float
) -> str:
    """Compile keyframes into a piecewise-linear ffmpeg expression of t.

    Uses keyframe simplification and a binary-tree conditional structure
    so expression nesting depth is O(log N) rather than O(N). This prevents
    FFmpeg's eval parser recursion limit (~96 nested calls) from crashing on
    clips longer than ~45 seconds. All commas are escaped for embedding inside
    a -vf/-filter_complex value.
    """
    if not keyframes:
        return "0"
    if len(keyframes) == 1:
        return f"{keyframes[0][1]:.0f}"

    # Simplify keyframes: eliminate redundant points on flat plateaus
    simplified = [keyframes[0]]
    for i in range(1, len(keyframes) - 1):
        prev_t, prev_v = simplified[-1]
        curr_t, curr_v = keyframes[i]
        next_t, next_v = keyframes[i + 1]
        if abs(curr_v - prev_v) < 0.2 and abs(next_v - curr_v) < 0.2:
            continue
        simplified.append((curr_t, curr_v))
    simplified.append(keyframes[-1])

    if len(simplified) == 1:
        return f"{simplified[0][1]:.0f}"

    segments: List[Tuple[float, float, str]] = []
    for i in range(len(simplified) - 1):
        t0, v0 = simplified[i]
        t1, v1 = simplified[i + 1]
        dt = max(1e-6, t1 - t0)
        seg_expr = f"({v0:.1f}+({v1:.1f}-{v0:.1f})*(t-{t0:.3f})/{dt:.5f})"
        segments.append((t0, t1, seg_expr))

    def _tree(segs: List[Tuple[float, float, str]]) -> str:
        if not segs:
            return "0"
        if len(segs) == 1:
            return segs[0][2]
        mid = len(segs) // 2
        split_t = segs[mid][0]
        left = _tree(segs[:mid])
        right = _tree(segs[mid:])
        return f"if(lt(t\\,{split_t:.3f})\\,{left}\\,{right})"

    expr = _tree(segments)
    clamped = f"max(0\\,min({max(max_offset, 0.0):.1f}\\,trunc({expr})))"
    return clamped


def cleanup_detector() -> None:
    with _detector_lock:
        detectors = list(_all_detectors)
        _all_detectors.clear()
    for detector in detectors:
        try:
            detector.close()
        except Exception:
            pass
    if hasattr(_detector_local, "face_detection"):
        delattr(_detector_local, "face_detection")


def detect_facecam_box_from_data_url(image_data_url: str) -> Optional[Dict[str, Any]]:
    """Detect a facecam webcam box from a JPEG data URL and return normalized {x, y, w, h}."""
    raw = str(image_data_url or "")
    if "," in raw:
        raw = raw.split(",", 1)[1]
    if not raw:
        return None
    try:
        import base64
        import cv2
        import numpy as np

        data = base64.b64decode(raw)
        arr = np.frombuffer(data, dtype=np.uint8)
        frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if frame is None:
            return None
        boxes = _detect_mediapipe(frame)
    except Exception:
        return None
    if not boxes:
        return None

    # Prefer faces in outer/corner regions or prominent face if only one
    def _rank(box: Tuple[float, float, float, float]) -> float:
        cx, cy, fw, fh = box
        corner_bonus = 1.5 if (cx < 0.35 or cx > 0.65) and (cy < 0.35 or cy > 0.65) else 1.0
        return fw * fh * corner_bonus

    cx, cy, fw, fh = max(boxes, key=_rank)
    w = max(0.18, min(0.48, fw * 2.5))
    h = max(0.22, min(0.55, fh * 2.4))
    x = max(0.0, min(1.0 - w, cx - w * 0.5))
    y = max(0.0, min(1.0 - h, cy - h * 0.45))
    return {
        "x": round(x, 4),
        "y": round(y, 4),
        "w": round(w, 4),
        "h": round(h, 4),
        "fit": "cover",
    }
