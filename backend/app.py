"""ElectroShorts engine — FastAPI entry point (Module 8, backend side).

Runs on 127.0.0.1:<port> (default 18080) inside the PyInstaller sidecar that
the Tauri shell supervises. Exposes:

* Job pipeline orchestration with Server-Sent Events progress
* License activation/status + middleware gating all rendering endpoints
* UGC avatar studio, multilingual dubbing and cloud publishing routes
* HTTP range streaming for rendered clips

On boot the engine prints `ELECTRO-ENGINE READY port=<port>` which the Rust
supervisor watches for.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import ctypes
import datetime
import hmac
import json
import os
import shutil
import threading
import time
import traceback
import uuid
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple
from urllib.parse import quote

import config
import database
from database import (
    PublishRecord,
    create_clip,
    create_project,
    get_clip,
    get_project,
    list_clips,
    list_projects,
    new_session,
    update_clip,
    update_project,
)

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from services import (
    cloud_storage_service,
    dubbing_service,
    face_tracker,
    highlight_service,
    licensing_service,
    subtitle_service,
    transcription_service,
    ugc_avatar_service,
)
from services import video_renderer
from services.licensing_service import LicenseError
from utils import ffmpeg_locator

app = FastAPI(title="ElectroShorts Engine", version=config.APP_VERSION, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def protect_local_api(request: Request, call_next):
    """A random per-launch capability protects all API and media routes.

    CORS alone does not prevent malicious sites from sending local requests.
    Native media elements need a query capability; other APIs require a header.
    """
    origin = request.headers.get("origin")
    if origin and origin not in config.CORS_ORIGINS:
        return JSONResponse(status_code=403, content={"detail": "Untrusted origin"})
    if config.PACKAGED and not config.ENGINE_TOKEN:
        return JSONResponse(status_code=503, content={"detail": "Desktop session unavailable"})
    if config.ENGINE_TOKEN and request.method != "OPTIONS":
        supplied = request.headers.get("x-electro-token", "")
        media_route = request.url.path.endswith(("/stream", "/thumb", "/events", "/download"))
        if not supplied and media_route:
            supplied = request.query_params.get("session", "")
        if not supplied or not hmac.compare_digest(supplied, config.ENGINE_TOKEN):
            return JSONResponse(status_code=401, content={"detail": "Desktop session required"})
    response = await call_next(request)
    response.headers["Referrer-Policy"] = "no-referrer"
    if request.url.path in ("/api/health", "/api/license/status", "/api/settings"):
        response.headers["Cache-Control"] = "no-store"
    return response

app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Job manager: thread-safe event fan-out consumed by SSE subscribers
# ---------------------------------------------------------------------------

PROGRESS_FIELDS = ("ready_clips", "failed_clips", "total_clips", "priority_complete", "stage_timings")


class Job:
    def __init__(self, job_id: str, kind: str) -> None:
        self.id = job_id
        self.kind = kind
        self.status = "running"
        self.events: List[Dict[str, Any]] = []
        self.lock = threading.Lock()
        self.changed = threading.Condition(self.lock)
        self.done = threading.Event()
        self.metrics: Dict[str, Any] = {}

    def emit(self, event: Dict[str, Any]) -> None:
        with self.changed:
            self.events.append({**event, "event_id": len(self.events) + 1})
            self.metrics.update({key: event[key] for key in PROGRESS_FIELDS if key in event})
            if event.get("type") in ("done", "error"):
                self.done.set()
            self.changed.notify_all()

    def iter_events(self, after_event_id: int = 0) -> Iterator[Optional[Dict[str, Any]]]:
        """Replay missed events, then follow the same log without a subscription race."""
        cursor = after_event_id
        while True:
            with self.changed:
                self.changed.wait_for(
                    lambda: cursor < len(self.events) or self.done.is_set(), timeout=15
                )
                pending = self.events[cursor:]
                finished = self.done.is_set()
            for event in pending:
                cursor = event["event_id"]
                yield event
                if event.get("type") in ("done", "error"):
                    return
            if finished:
                return
            if not pending:
                yield None  # SSE keep-alive


class JobManager:
    def __init__(self) -> None:
        self._jobs: Dict[str, Job] = {}
        self._lock = threading.Lock()

    def create(self, kind: str) -> Job:
        job = Job(uuid.uuid4().hex, kind)
        with self._lock:
            self._jobs[job.id] = job
        return job

    def get(self, job_id: str) -> Optional[Job]:
        with self._lock:
            return self._jobs.get(job_id)

    def finish(self, job: Job, error: Optional[str] = None, result: Optional[Dict] = None) -> None:
        with job.lock:
            metrics = dict(job.metrics)
        if error:
            job.status = "error"
            job.emit({"type": "error", "message": error, **metrics})
        else:
            job.status = "done"
            payload = {"type": "done", **metrics}
            if result:
                payload["result"] = result
                for key in (*PROGRESS_FIELDS, "message"):
                    if key in result:
                        payload[key] = result[key]
            job.emit(payload)


jobs = JobManager()


def run_job(kind: str, target, *args, **kwargs) -> Job:
    """Spawn a background pipeline thread with structured error handling."""
    job = jobs.create(kind)

    def wrapper() -> None:
        started = time.perf_counter()
        result: Optional[Dict[str, Any]] = None
        error: Optional[str] = None
        try:
            candidate = target(job, *args, **kwargs)
            result = candidate if isinstance(candidate, dict) else None
        except (LicenseError, RenderJobError) as exc:
            error = str(exc)
        except FileNotFoundError as exc:
            error = str(exc)
        except Exception as exc:  # noqa: BLE001 — report everything to the UI
            config.ensure_dirs()
            log_path = config.LOGS_DIR / f"job_{job.id}.log"
            try:
                log_path.write_text(traceback.format_exc(), encoding="utf-8")
            except OSError:
                pass
            error = f"{type(exc).__name__}: {exc} (details: {log_path.name})"

        # Store timing before the terminal event so History is immediately current.
        if kind == "pipeline" and args:
            fields: Dict[str, Any] = {
                "completed_at": datetime.datetime.now(datetime.timezone.utc),
                "processing_seconds": round(time.perf_counter() - started, 3),
            }
            if error:
                fields.update(status="error", error=error)
            update_project(str(args[0]), **fields)
        if kind == "render" and args and error:
            update_clip(str(args[0]), status="error", error=error)
            failed_clip = get_clip(str(args[0]))
            if failed_clip is not None:
                job.emit({"type": "clip", "clip": failed_clip.model_dump(mode="json")})
                refresh_project_clip_status(failed_clip.project_id)
        jobs.finish(job, error=error, result=result)

    threading.Thread(target=wrapper, daemon=True, name=f"job-{job.kind}-{job.id[:8]}").start()
    return job


class RenderJobError(RuntimeError):
    pass


def refresh_project_clip_status(project_id: str) -> None:
    """Keep a finished project's partial/error state accurate after a retry."""
    project = get_project(project_id)
    if project is None or project.status not in ("ready", "partial", "error"):
        return
    clips = list_clips(project_id)
    if not clips or any(clip.status not in ("ready", "error") for clip in clips):
        return
    ready = sum(clip.status == "ready" for clip in clips)
    failed = len(clips) - ready
    status = "ready" if not failed else "partial" if ready else "error"
    update_project(
        project_id, status=status,
        error=f"{ready}/{len(clips)} clips ready; {failed} failed. Check the failed clip cards for details." if failed else "",
    )


def emit_stage(
    job: Job,
    stage: str,
    status: str,
    progress: float,
    message: str = "",
    *,
    ready_clips: Optional[int] = None,
    failed_clips: Optional[int] = None,
    total_clips: Optional[int] = None,
    priority_complete: Optional[bool] = None,
    stage_timings: Optional[Dict[str, float]] = None,
    detection_provider: Optional[str] = None,
    transcription_provider: Optional[str] = None,
) -> None:
    event: Dict[str, Any] = {
        "type": "stage",
        "stage": stage,
        "status": status,
        "progress": round(progress, 4),
        "message": message,
    }
    if ready_clips is not None:
        event["ready_clips"] = ready_clips
    if failed_clips is not None:
        event["failed_clips"] = failed_clips
    if total_clips is not None:
        event["total_clips"] = total_clips
    if priority_complete is not None:
        event["priority_complete"] = priority_complete
    if stage_timings is not None:
        event["stage_timings"] = {
            key: round(float(value), 3) for key, value in stage_timings.items()
        }
    if detection_provider:
        event["detection_provider"] = detection_provider
    if transcription_provider:
        event["transcription_provider"] = transcription_provider
    job.emit(event)


def stage_progress(
    job: Job,
    stage: str,
    message: str,
    fraction: float,
    base: float,
    span: float,
    *,
    transcription_provider: Optional[str] = None,
) -> None:
    emit_stage(
        job,
        stage,
        "running",
        base + span * max(0.0, min(1.0, fraction)),
        message,
        transcription_provider=transcription_provider,
    )


# ---------------------------------------------------------------------------
# License gate
# ---------------------------------------------------------------------------


def require_license() -> None:
    if not licensing_service.is_licensed():
        raise HTTPException(
            status_code=403,
            detail={"error": "VALID_LICENSE_REQUIRED", "message": "An activated ElectroShorts license is required for this action."},
        )


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class NormalizedRegion(BaseModel):
    x: float = Field(default=0.0, ge=0.0, le=1.0)
    y: float = Field(default=0.0, ge=0.0, le=1.0)
    w: float = Field(default=1.0, ge=0.04, le=1.0)
    h: float = Field(default=1.0, ge=0.04, le=1.0)
    fit: str = Field(default="cover", pattern=r"^(cover|contain_blur|contain_black|stretch)$")


class CropConfig(BaseModel):
    mode: str = Field(
        default="auto",
        pattern=r"^(auto|center|gaming_top_facecam|gaming_bottom_facecam)$",
    )
    center: NormalizedRegion = Field(
        default_factory=lambda: NormalizedRegion(x=0.0, y=0.0, w=1.0, h=1.0, fit="cover")
    )
    facecam: NormalizedRegion = Field(
        default_factory=lambda: NormalizedRegion(x=0.02, y=0.62, w=0.28, h=0.34, fit="cover")
    )
    gameplay: NormalizedRegion = Field(
        default_factory=lambda: NormalizedRegion(x=0.0, y=0.0, w=1.0, h=1.0, fit="contain_blur")
    )
    split_ratio: float = Field(default=0.5, ge=0.25, le=0.75)
    facecam_position: str = Field(default="top", pattern=r"^(top|bottom)$")


class CaptionConfig(BaseModel):
    enabled: bool = True
    preset: str = Field(
        default="mrbeast",
        pattern=r"^(mrbeast|hormozi|cyan_pop|gaming_neon|minimal_pill|custom)$",
    )
    font: str = "Impact"
    font_size: int = Field(default=75, ge=28, le=140)
    base_color: str = Field(default="#FFFFFF", pattern=r"^#[0-9A-Fa-f]{6}$")
    highlight_color: str = Field(default="#FFD700", pattern=r"^#[0-9A-Fa-f]{6}$")
    outline_color: str = Field(default="#000000", pattern=r"^#[0-9A-Fa-f]{6}$")
    outline_width: float = Field(default=3.0, ge=0.0, le=8.0)
    box_enabled: bool = False
    box_color: str = Field(default="#000000", pattern=r"^#[0-9A-Fa-f]{6}$")
    box_opacity: float = Field(default=0.65, ge=0.0, le=1.0)
    uppercase: bool = False
    words_per_line: int = Field(default=4, ge=1, le=6)
    active_scale: int = Field(default=112, ge=100, le=140)
    position_preset: str = Field(
        default="lower_third",
        pattern=r"^(lower_third|center|seam|top|custom)$",
    )
    y_pct: Optional[float] = Field(default=None, ge=0.05, le=0.95)


class CaptionWordItem(BaseModel):
    word: str = Field(min_length=1)
    start: float = Field(ge=0.0)
    end: float = Field(ge=0.0)
    probability: float = 1.0


class SourcePreviewRequest(BaseModel):
    source_type: str = Field(default="file", pattern=r"^(file|url)$")
    source_value: str = Field(min_length=1)
    at_seconds: float = Field(default=5.0, ge=0.0)


class DetectFacecamRequest(BaseModel):
    image_data_url: str = Field(min_length=1)


class LicenseActivateRequest(BaseModel):
    license_key: str = Field(min_length=1)


class ProjectCreateRequest(BaseModel):
    source_type: str = "file"  # file | url
    source_value: str = Field(min_length=1)
    title: str = ""
    subtitle_style: str = "lower_third"
    subtitle_font: str = ""
    hw_encoder: str = ""
    processing_mode: str = ""
    priority_clip_count: Optional[int] = Field(default=None, ge=1, le=12)
    output_format: str = Field(default="9:16", pattern=r"^(9:16|1:1|16:9)$")
    crop_config: Optional[CropConfig] = None
    caption_config: Optional[CaptionConfig] = None


class RerenderRequest(BaseModel):
    layout_type: Optional[str] = None      # solo | split | gaming_split
    subtitle_style: Optional[str] = None   # lower_third | center | seam | top
    subtitle_font: Optional[str] = None
    hw_encoder: Optional[str] = None
    crop_config: Optional[CropConfig] = None
    caption_config: Optional[CaptionConfig] = None
    custom_words: Optional[List[CaptionWordItem]] = None


class UGCAvatarRequest(BaseModel):
    script: Dict[str, Dict[str, str]]
    avatar: Dict[str, Any] = {}
    lipsync_provider: str = "synclabs"


class UGCScriptRequest(BaseModel):
    product_url: str = ""
    product_brief: str = ""
    tone: str = "casual and authentic"
    audience: str = "general consumers"


class DubbingRequest(BaseModel):
    source_type: str = "clip"  # clip | file
    clip_id: str = ""
    file_path: str = ""
    target_language: str = "es"
    voice_id: str = ""
    ducking: bool = True
    ducking_db: float = -16.0


class PublishRequest(BaseModel):
    clip_id: str
    title: str = ""
    description: str = ""


class SettingsUpdateRequest(BaseModel):
    values: Dict[str, str] = {}


class ClipSaveRequest(BaseModel):
    destination: str = Field(min_length=1)


# ---------------------------------------------------------------------------
# Startup / health
# ---------------------------------------------------------------------------


@app.on_event("startup")
def on_startup() -> None:
    config.ensure_dirs()
    database.init_db()
    config.snapshot_startup_api_keys()
    from utils.release_logging import configure_logging, event
    configure_logging()
    licensing_service.initialize()
    event("ENGINE_STARTING", version=config.APP_VERSION)


@app.get("/api/health")
def health() -> Dict[str, Any]:
    ffmpeg_ok = True
    try:
        from utils import ffmpeg_locator

        ffmpeg_locator.ffmpeg()
        ffmpeg_locator.ffprobe()
    except FileNotFoundError:
        ffmpeg_ok = False
    return {
        "status": "ok",
        "engine": "electro-engine",
        "version": config.APP_VERSION,
        "session_token": config.ENGINE_TOKEN,
        "ffmpeg": ffmpeg_ok,
        "face_tracking": face_tracker.availability(),
        "license": licensing_service.serialized_state(),
        "settings": config.runtime_snapshot(),
    }


# ---------------------------------------------------------------------------
# Licensing
# ---------------------------------------------------------------------------


@app.get("/api/license/status")
def license_status() -> Dict[str, Any]:
    return licensing_service.serialized_state()


@app.post("/api/license/activate")
def license_activate(payload: LicenseActivateRequest) -> Dict[str, Any]:
    try:
        licensing_service.activate(payload.license_key)
    except LicenseError as exc:
        raise HTTPException(status_code=400, detail={"error": "ACTIVATION_FAILED", "message": str(exc)})
    return licensing_service.serialized_state()


@app.post("/api/license/revalidate")
def license_revalidate() -> Dict[str, Any]:
    try:
        licensing_service.revalidate()
    except LicenseError as exc:
        raise HTTPException(status_code=502, detail={"error": "REVALIDATION_FAILED", "message": str(exc)})
    return licensing_service.serialized_state()


@app.post("/api/license/deactivate")
def license_deactivate() -> Dict[str, Any]:
    return licensing_service.deactivate()


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


@app.get("/api/settings")
def get_settings() -> Dict[str, Any]:
    return config.runtime_snapshot()


@app.post("/api/settings")
def update_settings(payload: SettingsUpdateRequest) -> Dict[str, Any]:
    allowed = set(config.DEFAULT_SETTINGS) | {
        "gemini_api_key", "groq_api_key", "assemblyai_api_key", "elevenlabs_api_key",
        "fal_key", "synclabs_api_key", "huggingface_token", "elevenlabs_voice_id",
        "r2_access_key", "r2_secret_key",
    }
    cleaned = {key: str(value) for key, value in payload.values.items() if key in allowed}
    if "output_dir" in cleaned:
        raw_dir = cleaned["output_dir"].strip()
        if not raw_dir:
            cleaned["output_dir"] = ""
        else:
            target_dir = Path(raw_dir).expanduser()
            if target_dir.exists() and not target_dir.is_dir():
                raise HTTPException(
                    status_code=400,
                    detail={"error": "INVALID_OUTPUT_DIR", "message": "Saved shorts location must be a folder path, not a file."},
                )
            try:
                target_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise HTTPException(
                    status_code=400,
                    detail={"error": "INVALID_OUTPUT_DIR", "message": f"Cannot use output folder '{raw_dir}': {exc}"},
                ) from exc
            cleaned["output_dir"] = str(target_dir)
    config.set_settings_bulk(cleaned)
    return config.runtime_snapshot()


# ---------------------------------------------------------------------------
# Projects & clip pipeline
# ---------------------------------------------------------------------------

OUTPUT_FORMAT_SIZES: Dict[str, tuple[int, int]] = {
    "9:16": (1080, 1920),
    "1:1": (1080, 1080),
    "16:9": (1920, 1080),
}


@app.post("/api/projects", dependencies=[Depends(require_license)])
def create_project_endpoint(payload: ProjectCreateRequest) -> Dict[str, Any]:
    source_value = payload.source_value.strip()
    if not source_value:
        raise HTTPException(status_code=422, detail={"error": "EMPTY_SOURCE", "message": "Provide a media file or URL."})
    if payload.source_type == "url" and not video_renderer.is_url(source_value):
        raise HTTPException(status_code=422, detail={"error": "INVALID_URL", "message": "Source must be an http(s) URL."})
    if payload.source_type == "file" and not Path(source_value).is_file():
        raise HTTPException(status_code=422, detail={"error": "FILE_NOT_FOUND", "message": f"File not found: {source_value}"})

    output_width, output_height = OUTPUT_FORMAT_SIZES[payload.output_format]
    crop_config_json = (
        payload.crop_config.model_dump_json() if payload.crop_config is not None else ""
    )
    caption_config_json = (
        payload.caption_config.model_dump_json() if payload.caption_config is not None else ""
    )
    project = create_project(
        title=payload.title or Path(source_value).stem or "Untitled",
        source_type=payload.source_type,
        source_value=source_value,
        status="created",
        output_format=payload.output_format,
        output_width=output_width,
        output_height=output_height,
        crop_config_json=crop_config_json,
        caption_config_json=caption_config_json,
        processing_started_at=datetime.datetime.now(datetime.timezone.utc),
    )
    job = run_job("pipeline", run_ingest_pipeline, project.id, payload)
    return {"project_id": project.id, "job_id": job.id}


@app.get("/api/projects")
def list_projects_endpoint() -> List[Dict[str, Any]]:
    payloads: List[Dict[str, Any]] = []
    for project in list_projects():
        clips = list_clips(project.id)
        payload = project.model_dump(mode="json")
        payload.update(
            total_clips=len(clips),
            ready_clips=sum(clip.status == "ready" for clip in clips),
            failed_clips=sum(clip.status == "error" for clip in clips),
        )
        payloads.append(payload)
    return payloads


def _enrich_clip_seo(
    clip_data: Dict[str, Any],
    transcript: Optional[Dict[str, Any]],
    published: Optional[PublishRecord] = None,
) -> Dict[str, Any]:
    seo_title = str(clip_data.get("seo_title") or "").strip()
    seo_description = str(clip_data.get("seo_description") or "").strip()
    if published is not None:
        if not seo_title and published.title:
            seo_title = published.title.strip()
        if not seo_description and published.description:
            seo_description = published.description.strip()
    if not seo_title or not seo_description:
        excerpt = highlight_service.clip_transcript_excerpt(
            transcript or {},
            float(clip_data.get("start_time") or 0.0),
            float(clip_data.get("end_time") or 0.0),
        )
        fallback_title, fallback_desc = highlight_service.synthesize_clip_seo(
            str(clip_data.get("title") or ""),
            str(clip_data.get("rationale") or ""),
            excerpt,
        )
        seo_title = seo_title or fallback_title
        seo_description = seo_description or fallback_desc
    clip_data["seo_title"] = seo_title
    clip_data["seo_description"] = seo_description
    return clip_data


@app.get("/api/projects/{project_id}")
def get_project_endpoint(project_id: str) -> Dict[str, Any]:
    project = get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail={"error": "NOT_FOUND", "message": "Project not found."})
    raw_clips = list_clips(project_id)
    payload = project.model_dump(mode="json")
    transcript_obj: Optional[Dict[str, Any]] = None
    if payload.get("transcript_json"):
        try:
            transcript_obj = json.loads(payload.pop("transcript_json"))
        except json.JSONDecodeError:
            transcript_obj = None
    else:
        payload.pop("transcript_json", None)
    payload["transcript"] = transcript_obj

    published_by_clip: Dict[str, PublishRecord] = {}
    clip_ids = [c.id for c in raw_clips]
    if clip_ids:
        with new_session() as session:
            from sqlmodel import select
            records = session.exec(
                select(PublishRecord).where(PublishRecord.clip_id.in_(clip_ids)).order_by(PublishRecord.created_at.desc())
            ).all()
            for record in records:
                published_by_clip.setdefault(record.clip_id, record)

    payload["clips"] = [
        _enrich_clip_seo(clip.model_dump(mode="json"), transcript_obj, published_by_clip.get(clip.id))
        for clip in raw_clips
    ]
    return payload


@app.delete("/api/projects/{project_id}")
def delete_project_endpoint(project_id: str) -> Dict[str, Any]:
    project = get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail={"error": "NOT_FOUND", "message": "Project not found."})
    database.delete_project(project_id)
    return {"deleted": project_id}


@app.post("/api/clips/{clip_id}/rerender", dependencies=[Depends(require_license)])
def rerender_clip(clip_id: str, payload: RerenderRequest) -> Dict[str, Any]:
    clip = get_clip(clip_id)
    if clip is None:
        raise HTTPException(status_code=404, detail={"error": "NOT_FOUND", "message": "Clip not found."})
    project = get_project(clip.project_id)
    if project is None:
        raise HTTPException(status_code=404, detail={"error": "NOT_FOUND", "message": "Project not found."})
    update_clip(clip_id, status="queued", error="")
    job = run_job("render", run_render_only, clip_id, payload.model_dump())
    return {"job_id": job.id, "clip_id": clip_id}


# ---------------------------------------------------------------------------
# Ingest pipeline (transcribe -> highlights -> track -> render each clip)
# ---------------------------------------------------------------------------


def run_ingest_pipeline(job: Job, project_id: str, options: ProjectCreateRequest) -> Dict[str, Any]:
    project = get_project(project_id)
    if project is None:
        raise RenderJobError("Project disappeared from the database.")

    pipeline_started = time.perf_counter()
    stage_timings: Dict[str, float] = {"download": 0.0, "tracking": 0.0, "render": 0.0}

    def add_timing(stage: str, started: float) -> None:
        stage_timings[stage] = stage_timings.get(stage, 0.0) + (time.perf_counter() - started)

    processing_mode = (
        options.processing_mode or config.get_setting("processing_mode", "offline") or "offline"
    ).strip().lower()
    crop_cfg_dict = (
        options.crop_config.model_dump()
        if options.crop_config is not None
        else _parse_json_dict(project.crop_config_json)
    )
    caption_cfg_dict = (
        options.caption_config.model_dump()
        if options.caption_config is not None
        else _parse_json_dict(project.caption_config_json)
    )
    crop_mode = str((crop_cfg_dict or {}).get("mode") or "auto")
    effective_crop_cfg_json = json.dumps(crop_cfg_dict) if crop_cfg_dict else ""
    effective_caption_cfg_json = json.dumps(caption_cfg_dict) if caption_cfg_dict else ""
    output_size = (int(project.output_width), int(project.output_height))
    target_aspect = output_size[0] / max(1, output_size[1])
    targeted_url = project.source_type == "url" and processing_mode == "fast_cloud"
    source_url = project.source_value if project.source_type == "url" else ""

    emit_stage(job, "ingest", "running", 0.02, "Preparing source media")
    source_path = project.source_value
    metadata: Optional[Dict[str, Any]] = None
    if project.source_type == "url":
        dest = config.resolve_project_dir(project_id)
        download_started = time.perf_counter()
        try:
            if targeted_url:
                metadata = video_renderer.probe_url(project.source_value)
                source_path = video_renderer.download_audio_for_transcription(
                    url=project.source_value,
                    dest_dir=dest,
                    progress_cb=lambda msg, frac: stage_progress(
                        job, "ingest", msg, frac, 0.02, 0.13
                    ),
                )
            else:
                source_path = video_renderer.download_url(
                    url=project.source_value,
                    dest_dir=dest,
                    progress_cb=lambda msg, frac: stage_progress(
                        job, "ingest", msg, frac, 0.02, 0.13
                    ),
                )
        except video_renderer.RenderError as exc:
            update_project(project_id, status="error", error=str(exc))
            raise RenderJobError(str(exc)) from exc
        finally:
            add_timing("download", download_started)
        if not targeted_url:
            update_project(project_id, source_value=source_path)

    if not Path(source_path).is_file():
        raise RenderJobError(f"Source media not found: {source_path}")

    if metadata is None:
        try:
            metadata = video_renderer.probe_video(source_path)
        except video_renderer.RenderError as exc:
            update_project(project_id, status="error", error=str(exc))
            raise RenderJobError(str(exc))
    duration = metadata["duration"]
    if duration <= 1:
        raise RenderJobError("Source media has no usable duration.")
    update_project(project_id, duration=duration, status="transcribing")
    emit_stage(job, "ingest", "done", 0.15, f"{metadata['width']}x{metadata['height']} @ {metadata['fps']:.1f} fps, {duration:.0f}s")

    # --- Transcription -----------------------------------------------------
    active_transcription_provider = ""

    def _detect_transcription_platform(msg: str) -> Optional[str]:
        nonlocal active_transcription_provider
        for candidate in ("Groq", "Gemini", "Assembly AI", "Local Whisper"):
            if f"Transcription through {candidate}" in msg:
                active_transcription_provider = candidate
                break
        return active_transcription_provider or None

    try:
        transcript = transcription_service.transcribe(
            source_path,
            progress_cb=lambda msg, frac: stage_progress(
                job,
                "transcribe",
                msg,
                frac,
                0.15,
                0.35,
                transcription_provider=_detect_transcription_platform(msg),
            ),
            processing_mode=processing_mode,
        )
    except transcription_service.TranscriptionError as exc:
        update_project(project_id, status="error", error=str(exc))
        raise RenderJobError(str(exc))
    transcription_provider = str(transcript.get("provider") or active_transcription_provider or "Local Whisper")
    update_project(
        project_id,
        status="analyzing",
        language=transcript.get("language", ""),
        transcript_json=json.dumps(transcript, ensure_ascii=False),
    )
    emit_stage(
        job,
        "transcribe",
        "done",
        0.5,
        f"Transcription through {transcription_provider} · {len(transcript['words'])} words, language={transcript['language']}",
        transcription_provider=transcription_provider,
    )

    # --- Highlight detection ----------------------------------------------
    try:
        proposals = highlight_service.detect_highlights(
            transcript,
            progress_cb=lambda msg, frac: stage_progress(job, "highlights", msg, frac, 0.5, 0.15),
            processing_mode=processing_mode,
        )
    except highlight_service.HighlightError as exc:
        update_project(project_id, status="error", error=str(exc))
        raise RenderJobError(str(exc))
    if not proposals:
        raise RenderJobError("No highlights detected in this video.")

    detection_provider = str(
        proposals[0].get("detection_provider") or "Unknown"
    )
    emit_stage(
        job,
        "highlights",
        "done",
        0.65,
        f"Hook Detection: {detection_provider}",
        detection_provider=detection_provider,
    )

    clip_rows = []
    for index, proposal in enumerate(proposals, start=1):
        full_title = f"{index:02d} · {proposal['title']}"[:90]
        seo_title = str(proposal.get("seo_title") or "").strip()
        seo_description = str(proposal.get("seo_description") or "").strip()
        if not seo_title or not seo_description:
            excerpt = highlight_service.clip_transcript_excerpt(
                transcript, float(proposal["start_time"]), float(proposal["end_time"])
            )
            fallback_title, fallback_desc = highlight_service.synthesize_clip_seo(
                full_title, str(proposal.get("rationale") or ""), excerpt
            )
            seo_title = seo_title or fallback_title
            seo_description = seo_description or fallback_desc
        clip_layout = (
            "gaming_split"
            if crop_mode in ("gaming_top_facecam", "gaming_bottom_facecam")
            else ("center" if crop_mode == "center" else proposal["layout_type"])
        )
        clip = create_clip(
            project_id=project_id,
            title=full_title,
            start_time=proposal["start_time"],
            end_time=proposal["end_time"],
            hook_score=proposal["hook_score"],
            rationale=proposal["rationale"],
            detection_provider=str(
                proposal.get("detection_provider") or detection_provider
            ),
            layout_type=clip_layout,
            output_format=project.output_format,
            crop_config_json=effective_crop_cfg_json,
            caption_config_json=effective_caption_cfg_json,
            seo_title=seo_title,
            seo_description=seo_description,
            status="queued",
        )
        clip_rows.append(clip)

    clip_rows.sort(key=lambda item: (-float(item.hook_score), float(item.start_time)))
    total_clips = len(clip_rows)
    try:
        configured_priority = int(
            options.priority_clip_count
            or config.get_setting("priority_clip_count", "3")
            or 3
        )
    except (TypeError, ValueError):
        configured_priority = 3
    priority_target = min(total_clips, max(1, configured_priority))
    ready_count = 0
    failed_count = 0
    for clip in clip_rows:
        job.emit(
            {
                "type": "clip",
                "clip": clip.model_dump(mode="json"),
                "ready_clips": ready_count,
                "failed_clips": failed_count,
                "total_clips": total_clips,
                "priority_complete": False,
                "stage_timings": {key: round(value, 3) for key, value in stage_timings.items()},
            }
        )

    # --- Per-clip tracking & rendering (parallelized) ---------------------
    words = transcript.get("words", [])
    subtitle_style = options.subtitle_style or config.get_setting("subtitle_style", "lower_third")
    subtitle_font = options.subtitle_font or config.get_setting("subtitle_font", "Impact")
    encoder = options.hw_encoder or None

    rendered: List[Dict[str, Any]] = []
    full_video_fallback: Optional[str] = None
    full_fallback_attempted = False
    completed_count = 0
    reserved_output_paths: set[str] = set()
    batch_lock = threading.Lock()
    fallback_lock = threading.Lock()

    def total_ram_gb() -> float:
        if os.name == "nt":
            try:
                class _MemoryStatusEx(ctypes.Structure):
                    _fields_ = [
                        ("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                    ]
                status = _MemoryStatusEx()
                status.dwLength = ctypes.sizeof(_MemoryStatusEx)
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                    return status.ullTotalPhys / (1024 ** 3)
            except Exception:
                pass
        return 8.0

    def resolve_worker_count() -> int:
        if total_clips <= 1:
            return 1
        raw = (config.get_setting("render_workers", "auto") or "auto").strip().lower()
        if raw.isdigit():
            return max(1, min(total_clips, int(raw)))
        try:
            chosen = video_renderer.resolve_encoder(encoder)
        except Exception:
            chosen = "libx264"
        if chosen in ("h264_nvenc", "h264_qsv"):
            cap = 4 if total_ram_gb() >= 11.5 else 3
            return min(total_clips, cap)
        cores = os.cpu_count() or 2
        return min(total_clips, max(2, min(3, cores // 2)))

    def snapshot_metrics() -> Dict[str, Any]:
        return {
            "ready_clips": ready_count,
            "failed_clips": failed_count,
            "total_clips": total_clips,
            "priority_complete": ready_count >= priority_target,
            "stage_timings": {key: round(value, 3) for key, value in stage_timings.items()},
        }

    def resolve_clip_source(clip, clip_dir: Path, clip_base: float, clip_span: float) -> Tuple[str, float, float]:
        nonlocal full_video_fallback, full_fallback_attempted
        with fallback_lock:
            existing_fallback = full_video_fallback
        if not targeted_url:
            return source_path, float(clip.start_time), float(clip.end_time)
        if existing_fallback is not None:
            return existing_fallback, float(clip.start_time), float(clip.end_time)

        download_started = time.perf_counter()
        try:
            section_path, padded_start, _padded_end = video_renderer.download_clip_section(
                source_url,
                clip.start_time,
                clip.end_time,
                clip_dir / "source-section.mp4",
                ffmpeg_locator.ffmpeg(),
                progress_cb=lambda msg, frac, base=clip_base, span=clip_span: stage_progress(
                    job, "download", msg, frac, base, span * 0.2
                ),
            )
            rel_start = max(0.0, float(clip.start_time) - padded_start)
            rel_end = rel_start + (float(clip.end_time) - float(clip.start_time))
            return section_path, rel_start, rel_end
        except video_renderer.RenderError as exc:
            with fallback_lock:
                with batch_lock:
                    metrics = snapshot_metrics()
                emit_stage(
                    job,
                    "download",
                    "running",
                    clip_base,
                    f"Section download failed ({exc}); downloading one 720p fallback source",
                    **metrics,
                )
                if full_video_fallback is not None:
                    return full_video_fallback, float(clip.start_time), float(clip.end_time)
                if full_fallback_attempted:
                    raise video_renderer.RenderError(
                        "Section download failed and the full-source fallback already failed."
                    ) from exc
                full_fallback_attempted = True
                full_video_fallback = video_renderer.download_url(
                    source_url,
                    config.resolve_project_dir(project_id),
                    progress_cb=lambda msg, frac, base=clip_base, span=clip_span: stage_progress(
                        job, "download", msg, frac, base, span * 0.2
                    ),
                    max_height=720,
                )
                return full_video_fallback, float(clip.start_time), float(clip.end_time)
        finally:
            with batch_lock:
                add_timing("download", download_started)

    preloaded_zero: Optional[Tuple[str, float, float]] = None
    preloaded_zero_error: Optional[Exception] = None
    if targeted_url and clip_rows:
        first_clip = clip_rows[0]
        first_span = 0.35 / max(1, total_clips)
        try:
            preloaded_zero = resolve_clip_source(
                first_clip,
                config.resolve_clip_dir(project_id, first_clip.id),
                0.65,
                first_span,
            )
        except Exception as exc:
            preloaded_zero_error = exc

    def process_one_clip(index: int, clip) -> None:
        nonlocal ready_count, failed_count, completed_count
        clip_span = 0.35 / max(1, total_clips)
        clip_base = 0.65 + clip_span * index
        try:
            clip_dir = config.resolve_clip_dir(project_id, clip.id)
            if index == 0 and preloaded_zero_error is not None:
                raise preloaded_zero_error
            if index == 0 and preloaded_zero is not None:
                track_source, track_start, track_end = preloaded_zero
            else:
                track_source, track_start, track_end = resolve_clip_source(
                    clip, clip_dir, clip_base, clip_span
                )

            update_clip(clip.id, status="tracking")
            with batch_lock:
                metrics = snapshot_metrics()
            if crop_mode in ("center", "gaming_top_facecam", "gaming_bottom_facecam") and crop_cfg_dict:
                mode_label = (
                    "Applying center alignment (no facecam)"
                    if crop_mode == "center"
                    else "Applying Gaming Split framing"
                )
                emit_stage(
                    job,
                    "tracking",
                    "running",
                    clip_base + clip_span * 0.25,
                    f"{mode_label} for '{clip.title}'",
                    **metrics,
                )
                plan = _build_custom_crop_plan(
                    crop_cfg_dict,
                    track_source,
                    track_start,
                    track_end,
                    target_aspect=target_aspect,
                    output_size=output_size,
                )
            else:
                emit_stage(
                    job,
                    "tracking",
                    "running",
                    clip_base + clip_span * 0.2,
                    f"Tracking faces for '{clip.title}'",
                    **metrics,
                )
                tracking_started = time.perf_counter()
                try:
                    plan = face_tracker.track_clip(
                        track_source,
                        track_start,
                        track_end,
                        progress_cb=lambda msg, frac, base=clip_base, span=clip_span: stage_progress(
                            job, "tracking", msg, frac, base + span * 0.2, span * 0.25
                        ),
                    )
                except Exception as exc:  # tracker failure -> static centered crop
                    plan = _fallback_crop_plan(
                        track_source, track_start, track_end, target_aspect=target_aspect
                    )
                    with batch_lock:
                        metrics = snapshot_metrics()
                    emit_stage(
                        job,
                        "tracking",
                        "running",
                        clip_base + clip_span * 0.4,
                        f"Face tracking unavailable ({exc}); using centered crop",
                        **metrics,
                    )
                finally:
                    with batch_lock:
                        add_timing("tracking", tracking_started)

                plan = _select_crop_plan_layout(plan, clip.layout_type)
                plan = _retarget_crop_plan(plan, target_aspect, output_size)
            plan["output"] = {
                "format": project.output_format,
                "width": output_size[0],
                "height": output_size[1],
            }
            update_clip(clip.id, crop_plan_json=json.dumps(plan), status="rendering")

            clip_duration = clip.end_time - clip.start_time
            effective_sub_style = (
                "seam" if crop_mode.startswith("gaming_") and not options.subtitle_style else subtitle_style
            )
            try:
                ass_path = subtitle_service.build_ass(
                    subtitle_service.clip_words(words, clip.start_time, clip.end_time),
                    clip_dir / "karaoke.ass",
                    style=effective_sub_style,
                    font=subtitle_font,
                    output_size=output_size,
                    caption_config=caption_cfg_dict,
                )
            except ValueError as exc:
                emit_stage(
                    job, "render", "running", clip_base + clip_span * 0.45,
                    f"Subtitle skipped for '{clip.title}': {exc}",
                )
                ass_path = subtitle_service.write_empty_ass(
                    clip_dir / "empty.ass", output_size=output_size
                )

            with batch_lock:
                output_path = video_renderer.resolve_clip_output_path(
                    config.output_dir() / project_id,
                    clip.title,
                    clip.id,
                    existing_path=clip.video_path,
                    reserved_paths=reserved_output_paths,
                )
            render_started = time.perf_counter()
            try:
                video_renderer.render_clip(
                    track_source, output_path, plan,
                    ass_path=ass_path or clip_dir / "empty.ass",
                    clip_start=track_start,
                    clip_duration=clip_duration,
                    encoder=encoder,
                    progress_cb=lambda msg, frac, title=clip.title, base=clip_base, span=clip_span: stage_progress(
                        job, "render", f"{title}: {msg}", frac,
                        base + span * 0.45, span * 0.55
                    ),
                )
                thumb_path = video_renderer.extract_thumbnail(
                    str(output_path), clip_dir / "thumb.webp", at_seconds=1.0,
                    output_size=output_size,
                )
            finally:
                with batch_lock:
                    add_timing("render", render_started)

            update_clip(
                clip.id,
                status="ready",
                video_path=str(output_path),
                thumb_path=str(thumb_path),
                subtitle_path=str(ass_path),
                error="",
            )
            updated = get_clip(clip.id)
            with batch_lock:
                ready_count += 1
                completed_count += 1
                rendered.append({"clip_id": clip.id, "video_path": str(output_path)})
                metrics = snapshot_metrics()
                if updated is not None:
                    job.emit({"type": "clip", "clip": updated.model_dump(mode="json"), **metrics})
                emit_stage(
                    job,
                    "render",
                    "running",
                    0.65 + 0.35 * (completed_count / max(1, total_clips)),
                    f"{ready_count}/{total_clips} clips ready",
                    **metrics,
                )
        except Exception as exc:  # Each clip is independent; preserve the rest of the batch.
            error = f"{type(exc).__name__}: {exc}"
            update_clip(clip.id, status="error", error=error)
            failed = get_clip(clip.id)
            with batch_lock:
                failed_count += 1
                completed_count += 1
                metrics = snapshot_metrics()
                if failed is not None:
                    job.emit({"type": "clip", "clip": failed.model_dump(mode="json"), **metrics})
                emit_stage(
                    job,
                    "render",
                    "error",
                    0.65 + 0.35 * (completed_count / max(1, total_clips)),
                    f"Clip failed for '{clip.title}': {error}",
                    **metrics,
                )

    workers = resolve_worker_count()
    try:
        if workers <= 1:
            for index, clip in enumerate(clip_rows):
                process_one_clip(index, clip)
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
                futures = [
                    executor.submit(process_one_clip, index, clip)
                    for index, clip in enumerate(clip_rows)
                ]
                for fut in concurrent.futures.as_completed(futures):
                    fut.result()
    finally:
        face_tracker.cleanup_detector()

    if not rendered:
        update_project(project_id, status="error", error="All clip renders failed.")
        raise RenderJobError("All clip renders failed. Check the engine logs and ffmpeg availability.")

    summary = f"{ready_count}/{total_clips} clips ready"
    if failed_count:
        summary += f"; {failed_count} failed. Check the failed clip cards for details."
    update_project(
        project_id, status="partial" if failed_count else "ready",
        error=summary if failed_count else "",
    )
    stage_timings["total"] = time.perf_counter() - pipeline_started
    if targeted_url:
        emit_stage(
            job,
            "download",
            "done",
            1.0,
            "Source download attempts finished",
            ready_clips=ready_count,
            failed_clips=failed_count,
            total_clips=total_clips,
            priority_complete=ready_count >= priority_target,
            stage_timings=stage_timings,
        )
    emit_stage(
        job,
        "render",
        "error" if failed_count else "done",
        1.0,
        summary,
        ready_clips=ready_count,
        failed_clips=failed_count,
        total_clips=total_clips,
        priority_complete=ready_count >= priority_target,
        stage_timings=stage_timings,
    )
    return {
        "project_id": project_id,
        "message": summary,
        "rendered": len(rendered),
        "clips": [c["clip_id"] for c in rendered],
        "ready_clips": ready_count,
        "failed_clips": failed_count,
        "total_clips": total_clips,
        "priority_complete": ready_count >= priority_target,
        "stage_timings": {key: round(value, 3) for key, value in stage_timings.items()},
    }


def _parse_json_dict(raw: str) -> Optional[Dict[str, Any]]:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def _build_custom_crop_plan(
    crop_cfg: Dict[str, Any],
    source_path: str,
    start: float,
    end: float,
    *,
    target_aspect: float,
    output_size: tuple[int, int],
) -> Dict[str, Any]:
    """Compile normalized Demo Studio crop_config (center or gaming split) into a render plan."""
    try:
        metadata = video_renderer.probe_video(source_path)
    except video_renderer.RenderError:
        metadata = {"width": 1920, "height": 1080}
    source_w, source_h = int(metadata["width"]), int(metadata["height"])
    mode = str((crop_cfg or {}).get("mode") or "center").lower()

    if mode in ("gaming_top_facecam", "gaming_bottom_facecam"):
        facecam_pos = (
            "bottom"
            if mode == "gaming_bottom_facecam"
            else str(crop_cfg.get("facecam_position") or "top").lower()
        )
        return {
            "layout": "gaming_split",
            "source": {"w": source_w, "h": source_h},
            "output": {"width": int(output_size[0]), "height": int(output_size[1])},
            "gaming": {
                "facecam_position": facecam_pos,
                "split_ratio": max(0.25, min(0.75, float(crop_cfg.get("split_ratio", 0.5)))),
                "facecam": dict(crop_cfg.get("facecam") or {"x": 0.02, "y": 0.62, "w": 0.28, "h": 0.34, "fit": "cover"}),
                "gameplay": dict(crop_cfg.get("gameplay") or {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0, "fit": "contain_blur"}),
            },
        }

    center_region = dict((crop_cfg or {}).get("center") or {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0, "fit": "cover"})
    is_full_cover = (
        float(center_region.get("x", 0.0)) <= 0.001
        and float(center_region.get("y", 0.0)) <= 0.001
        and float(center_region.get("w", 1.0)) >= 0.999
        and float(center_region.get("h", 1.0)) >= 0.999
        and str(center_region.get("fit", "cover")).lower() == "cover"
    )
    if is_full_cover:
        plan = _fallback_crop_plan(
            source_path, start, end, target_aspect=target_aspect, center_override=0.5
        )
        plan["output"] = {"width": int(output_size[0]), "height": int(output_size[1])}
        return plan

    return {
        "layout": "static_crop",
        "source": {"w": source_w, "h": source_h},
        "output": {"width": int(output_size[0]), "height": int(output_size[1])},
        "region": center_region,
    }


def _fallback_crop_plan(
    source_path: str,
    start: float,
    end: float,
    target_aspect: float = 9.0 / 16.0,
    *,
    center_override: Optional[float] = None,
) -> Dict[str, Any]:
    """Static centered crop for the requested format when tracking fails or Center mode is chosen."""
    try:
        metadata = video_renderer.probe_video(source_path)
    except video_renderer.RenderError:
        metadata = {"width": 1920, "height": 1080}
    source_w, source_h = metadata["width"], metadata["height"]
    source_aspect = source_w / max(1, source_h)
    target_aspect = max(0.1, float(target_aspect))
    if source_aspect > target_aspect:
        crop_h = float(source_h)
        crop_w = min(float(source_w), crop_h * target_aspect)
        axis = "x"
    else:
        crop_w = float(source_w)
        crop_h = min(float(source_h), crop_w / target_aspect)
        axis = "y"
    center = center_override if center_override is not None else (0.5 if axis == "x" else 0.45)
    duration = max(0.5, end - start)
    series = [[round(t, 3), center] for t in [0.0, round(duration, 3)]]
    return {
        "layout": "solo",
        "source": {"w": source_w, "h": source_h},
        "crop": {"w": crop_w, "h": crop_h, "axis": axis},
        "solo": {"series": series},
    }


def _select_crop_plan_layout(
    plan: Dict[str, Any],
    requested_layout: Optional[str],
    *,
    require_split: bool = False,
) -> Dict[str, Any]:
    """Make the selected layout and the crop-plan payload agree.

    Face tracking can legitimately detect two persistent faces and return a
    split plan even when hook analysis selected a solo presentation.  A layout
    label must never be changed without also supplying the matching series.
    The split ``a`` series follows the largest (primary) detected face, so it is
    the best solo framing when collapsing a two-person plan.
    """
    if not isinstance(plan, dict):
        raise RenderJobError("Face tracking returned an invalid crop plan.")

    split = plan.get("split")
    has_split = (
        isinstance(split, dict)
        and isinstance(split.get("a"), list)
        and bool(split["a"])
        and isinstance(split.get("b"), list)
        and bool(split["b"])
    )
    solo = plan.get("solo")
    has_solo = (
        isinstance(solo, dict)
        and isinstance(solo.get("series"), list)
        and bool(solo["series"])
    )
    requested = requested_layout if requested_layout in ("solo", "split") else plan.get("layout")

    if requested == "split" and has_split:
        plan["layout"] = "split"
        return plan
    if requested == "split" and require_split:
        raise RenderJobError("Split layout requires two tracked speakers; re-run analysis.")
    if has_solo:
        plan["layout"] = "solo"
        return plan
    if has_split:
        plan["solo"] = {"series": [list(sample) for sample in split["a"]]}
        plan["layout"] = "solo"
        return plan

    raise RenderJobError("Face tracking returned a crop plan with no usable tracking series.")


def _retarget_crop_plan(
    plan: Dict[str, Any],
    target_aspect: float,
    output_size: tuple[int, int],
) -> Dict[str, Any]:
    """Adapt an existing tracking plan to a square, vertical, or wide canvas.

    Face coordinates are stored as normalized center samples, so the expensive
    detection pass is reusable while only the crop geometry changes.
    """
    source = plan.get("source", {})
    source_w = float(source.get("w", 1920))
    source_h = float(source.get("h", 1080))
    original_axis = plan.get("crop", {}).get("axis", "x")
    crop_aspect = max(0.1, float(target_aspect))
    if plan.get("layout") == "split" and "split" in plan:
        out_w, out_h = output_size
        seam_px = min(face_tracker.SEAM_PX, max(2, int(out_h * 0.0625)))
        crop_aspect = out_w / max(2, (out_h - seam_px) // 2)

    if source_w / max(1.0, source_h) > crop_aspect:
        crop_h = source_h
        crop_w = min(source_w, crop_h * crop_aspect)
        axis = "x"
    else:
        crop_w = source_w
        crop_h = min(source_h, crop_w / crop_aspect)
        axis = "y"

    # If the target changes the pan axis, preserve timestamps but use a stable
    # centered coordinate on the new axis instead of misreading X as Y.
    if axis != original_axis:
        if plan.get("layout") == "split" and "split" in plan:
            for key in ("a", "b"):
                series = plan["split"].get(key, [])
                plan["split"][key] = [[float(item[0]), 0.5] for item in series]
        elif "solo" in plan:
            series = plan["solo"].get("series", [])
            center = 0.5 if axis == "x" else 0.45
            plan["solo"]["series"] = [[float(item[0]), center] for item in series]

    plan["crop"] = {"w": crop_w, "h": crop_h, "axis": axis}
    plan["output"] = {
        "width": int(output_size[0]),
        "height": int(output_size[1]),
    }
    return plan


def run_render_only(job: Job, clip_id: str, options: Dict[str, Any]) -> Dict[str, Any]:
    clip = get_clip(clip_id)
    if clip is None:
        raise RenderJobError("Clip not found.")
    project = get_project(clip.project_id)
    if project is None:
        raise RenderJobError("Project not found.")
    output_size = (int(project.output_width), int(project.output_height))
    target_aspect = output_size[0] / max(1, output_size[1])
    words: List[Dict[str, Any]] = []
    if project.transcript_json:
        try:
            words = json.loads(project.transcript_json).get("words", [])
        except json.JSONDecodeError:
            words = []

    clip_dir = config.resolve_clip_dir(clip.project_id, clip.id)
    source_path = project.source_value
    render_start = float(clip.start_time)
    render_end = float(clip.end_time)
    if project.source_type == "url":
        project_dir = config.resolve_project_dir(clip.project_id)
        cached_source = project_dir / "source.mp4"
        if cached_source.is_file() and cached_source.stat().st_size > 0:
            source_path = str(cached_source)
        else:
            emit_stage(job, "download", "running", 0.02, "Downloading this clip's source section")
            try:
                source_path, padded_start, _padded_end = video_renderer.download_clip_section(
                    project.source_value,
                    clip.start_time,
                    clip.end_time,
                    clip_dir / "source-section.mp4",
                    ffmpeg_locator.ffmpeg(),
                    progress_cb=lambda msg, frac: stage_progress(
                        job, "download", msg, frac, 0.02, 0.13
                    ),
                )
                render_start = max(0.0, float(clip.start_time) - padded_start)
                render_end = render_start + (float(clip.end_time) - float(clip.start_time))
            except video_renderer.RenderError as exc:
                emit_stage(
                    job,
                    "download",
                    "running",
                    0.06,
                    f"Section download failed ({exc}); downloading 720p fallback source",
                )
                try:
                    source_path = video_renderer.download_url(
                        project.source_value,
                        project_dir,
                        progress_cb=lambda msg, frac: stage_progress(
                            job, "download", msg, frac, 0.06, 0.09
                        ),
                        max_height=720,
                    )
                except video_renderer.RenderError as fallback_exc:
                    raise RenderJobError(str(fallback_exc)) from fallback_exc
            emit_stage(job, "download", "done", 0.15, "Clip source section ready")
    elif not Path(source_path).is_file():
        raise RenderJobError(f"Source media not found: {source_path}")

    opts = options or {}
    req_crop_cfg = opts.get("crop_config")
    crop_cfg_dict = (
        req_crop_cfg
        if isinstance(req_crop_cfg, dict)
        else (_parse_json_dict(clip.crop_config_json) or _parse_json_dict(project.crop_config_json))
    )
    req_caption_cfg = opts.get("caption_config")
    caption_cfg_dict = (
        req_caption_cfg
        if isinstance(req_caption_cfg, dict)
        else (_parse_json_dict(clip.caption_config_json) or _parse_json_dict(project.caption_config_json))
    )
    crop_mode = str((crop_cfg_dict or {}).get("mode") or "auto")
    requested_layout = opts.get("layout_type")

    use_custom_crop = bool(
        crop_cfg_dict
        and crop_mode in ("center", "gaming_top_facecam", "gaming_bottom_facecam")
        and requested_layout not in ("solo", "split")
    )

    if use_custom_crop and crop_cfg_dict is not None:
        emit_stage(job, "tracking", "running", 0.08, f"Applying {crop_mode} framing")
        plan = _build_custom_crop_plan(
            crop_cfg_dict,
            source_path,
            render_start,
            render_end,
            target_aspect=target_aspect,
            output_size=output_size,
        )
        next_layout = "gaming_split" if crop_mode.startswith("gaming_") else "center"
    else:
        emit_stage(job, "tracking", "running", 0.05, "Recomputing crop plan")
        try:
            plan = face_tracker.track_clip(source_path, render_start, render_end)
        except Exception as exc:
            plan = _fallback_crop_plan(
                source_path, render_start, render_end, target_aspect=target_aspect
            )
            emit_stage(job, "tracking", "running", 0.1, f"Face tracking unavailable ({exc}); centered crop")
        plan = _select_crop_plan_layout(
            plan,
            requested_layout or clip.layout_type,
            require_split=requested_layout == "split",
        )
        plan = _retarget_crop_plan(plan, target_aspect, output_size)
        next_layout = str(plan.get("layout") or clip.layout_type)

    plan["output"] = {
        "format": project.output_format,
        "width": output_size[0],
        "height": output_size[1],
    }

    custom_words_raw = opts.get("custom_words")
    custom_words_json = clip.custom_words_json
    clip_word_list: List[Dict[str, Any]]
    if isinstance(custom_words_raw, list):
        clip_word_list = [dict(item) for item in custom_words_raw if str(item.get("word", "")).strip()]
        custom_words_json = json.dumps(clip_word_list, ensure_ascii=False)
    elif clip.custom_words_json:
        try:
            clip_word_list = json.loads(clip.custom_words_json)
        except json.JSONDecodeError:
            clip_word_list = subtitle_service.clip_words(words, clip.start_time, clip.end_time)
    else:
        clip_word_list = subtitle_service.clip_words(words, clip.start_time, clip.end_time)

    update_clip(
        clip_id,
        layout_type=next_layout,
        crop_plan_json=json.dumps(plan),
        crop_config_json=json.dumps(crop_cfg_dict) if crop_cfg_dict else clip.crop_config_json,
        caption_config_json=json.dumps(caption_cfg_dict) if caption_cfg_dict else clip.caption_config_json,
        custom_words_json=custom_words_json,
        status="rendering",
    )

    style = opts.get("subtitle_style") or (caption_cfg_dict or {}).get("position_preset") or config.get_setting("subtitle_style", "lower_third")
    font = opts.get("subtitle_font") or (caption_cfg_dict or {}).get("font") or config.get_setting("subtitle_font", "Impact")
    try:
        ass_path = subtitle_service.build_ass(
            clip_word_list,
            clip_dir / "karaoke.ass",
            style=style,
            font=font,
            output_size=output_size,
            caption_config=caption_cfg_dict,
        )
    except ValueError:
        ass_path = subtitle_service.write_empty_ass(
            clip_dir / "empty.ass", output_size=output_size
        )
    output_path = video_renderer.resolve_clip_output_path(
        config.output_dir() / clip.project_id,
        clip.title,
        clip.id,
        existing_path=clip.video_path,
    )
    video_renderer.render_clip(
        source_path, output_path, plan, ass_path=ass_path,
        clip_start=render_start, clip_duration=clip.end_time - clip.start_time,
        encoder=(options or {}).get("hw_encoder") or None,
        progress_cb=lambda msg, frac: stage_progress(job, "render", f"{clip.title}: {msg}", frac, 0.1, 0.8),
    )
    thumb_path = video_renderer.extract_thumbnail(
        str(output_path), clip_dir / "thumb.webp", at_seconds=1.0,
        output_size=output_size,
    )
    update_clip(clip_id, status="ready", video_path=str(output_path), thumb_path=str(thumb_path),
                subtitle_path=str(ass_path), error="")
    refresh_project_clip_status(clip.project_id)
    updated = get_clip(clip_id)
    if updated is not None:
        job.emit({"type": "clip", "clip": updated.model_dump(mode="json")})
    emit_stage(job, "render", "done", 1.0, "Re-render complete")
    return {"clip_id": clip_id, "video_path": str(output_path)}


# ---------------------------------------------------------------------------
# UGC avatar studio
# ---------------------------------------------------------------------------


@app.post("/api/ugc/script", dependencies=[Depends(require_license)])
def ugc_script(payload: UGCScriptRequest) -> Dict[str, Any]:
    try:
        script = ugc_avatar_service.generate_script(
            product_url=payload.product_url,
            product_brief=payload.product_brief,
            tone=payload.tone,
            audience=payload.audience,
        )
    except ugc_avatar_service.UGCError as exc:
        raise HTTPException(status_code=502, detail={"error": "SCRIPT_FAILED", "message": str(exc)})
    return {"script": script}


@app.post("/api/ugc/avatar", dependencies=[Depends(require_license)])
def ugc_avatar(payload: UGCAvatarRequest) -> Dict[str, Any]:
    job = run_job(
        "ugc", run_ugc_job, payload.script, payload.avatar, payload.lipsync_provider
    )
    return {"job_id": job.id}


def run_ugc_job(job: Job, script: Dict[str, Any], avatar: Dict[str, Any], provider: str) -> Dict[str, Any]:
    dest_dir = config.WORK_DIR / f"ugc_{uuid.uuid4().hex[:8]}"
    dest_dir.mkdir(parents=True, exist_ok=True)
    try:
        result = ugc_avatar_service.run_ugc_pipeline(
            script, avatar, dest_dir,
            progress_cb=lambda msg, frac: emit_stage(job, "ugc", "running", frac, msg),
            lipsync_provider=provider,
        )
    except ugc_avatar_service.UGCError as exc:
        raise RenderJobError(str(exc))
    emit_stage(job, "ugc", "done", 1.0, "Avatar video ready")
    return {"video_path": result["video_path"], "video_url": result.get("video_url", ""),
            "image_path": result.get("image_path", "")}


# ---------------------------------------------------------------------------
# Dubbing
# ---------------------------------------------------------------------------


@app.post("/api/dubbing", dependencies=[Depends(require_license)])
def dubbing(payload: DubbingRequest) -> Dict[str, Any]:
    if payload.source_type == "clip":
        clip = get_clip(payload.clip_id) if payload.clip_id else None
        if clip is None:
            raise HTTPException(status_code=404, detail={"error": "NOT_FOUND", "message": "Clip not found."})
        project = get_project(clip.project_id)
        if project is None:
            raise HTTPException(status_code=404, detail={"error": "NOT_FOUND", "message": "Project not found."})
        # Dub the rendered clip itself (clip-relative timing); the project
        # transcript is absolute-time and would misalign with the clip.
        source_path = clip.video_path or project.source_value
    else:
        source_path = payload.file_path
        if not source_path or not Path(source_path).is_file():
            raise HTTPException(status_code=422, detail={"error": "FILE_NOT_FOUND", "message": f"File not found: {source_path}"})

    job = run_job(
        "dubbing", run_dubbing_job, source_path,
        payload.target_language, payload.voice_id, payload.ducking,
        payload.ducking_db,
    )
    return {"job_id": job.id}


def run_dubbing_job(
    job: Job, source_path: str, target_language: str,
    voice_id: str, ducking: bool, ducking_db: float,
) -> Dict[str, Any]:
    dub_provider = ""

    def _detect_dub_platform(msg: str) -> Optional[str]:
        nonlocal dub_provider
        for candidate in ("Groq", "Gemini", "Assembly AI", "Local Whisper"):
            if f"Transcription through {candidate}" in msg:
                dub_provider = candidate
                break
        return dub_provider or None

    emit_stage(job, "transcribe", "running", 0.02, "Preparing audio transcription")
    try:
        transcript = transcription_service.transcribe(
            source_path,
            progress_cb=lambda msg, frac: stage_progress(
                job,
                "transcribe",
                msg,
                frac,
                0.02,
                0.18,
                transcription_provider=_detect_dub_platform(msg),
            ),
        )
    except transcription_service.TranscriptionError as exc:
        raise RenderJobError(str(exc))
    final_dub_provider = str(transcript.get("provider") or dub_provider or "Local Whisper")
    emit_stage(
        job,
        "transcribe",
        "done",
        0.2,
        f"Transcription through {final_dub_provider}",
        transcription_provider=final_dub_provider,
    )

    dest_dir = config.WORK_DIR / f"dub_{uuid.uuid4().hex[:8]}"
    try:
        result = dubbing_service.run_dubbing_pipeline(
            source_path, transcript, dest_dir,
            target_language=target_language,
            voice_id=voice_id,
            ducking=ducking,
            ducking_db=ducking_db,
            progress_cb=lambda msg, frac: emit_stage(job, "dubbing", "running", frac, msg),
        )
    except dubbing_service.DubbingError as exc:
        raise RenderJobError(str(exc))
    emit_stage(job, "dubbing", "done", 1.0, "Dubbing complete")
    return {"video_path": result["video_path"], "language": result["language"], "turns": result["turns"]}


# ---------------------------------------------------------------------------
# Cloud publishing
# ---------------------------------------------------------------------------


@app.post("/api/publish", dependencies=[Depends(require_license)])
def publish(payload: PublishRequest) -> Dict[str, Any]:
    clip = get_clip(payload.clip_id)
    if clip is None:
        raise HTTPException(status_code=404, detail={"error": "NOT_FOUND", "message": "Clip not found."})
    if not clip.video_path or not Path(clip.video_path).is_file():
        raise HTTPException(status_code=409, detail={"error": "NOT_RENDERED", "message": "Render the clip before publishing."})
    thumb = Path(clip.thumb_path) if clip.thumb_path else None
    if thumb is None or not thumb.is_file():
        try:
            thumb = video_renderer.extract_thumbnail(clip.video_path, Path(clip.video_path).with_suffix(".webp"))
        except video_renderer.RenderError as exc:
            raise HTTPException(status_code=500, detail={"error": "THUMB_FAILED", "message": f"Could not produce a thumbnail: {exc}"})
    try:
        urls = cloud_storage_service.publish_clip(
            clip_id=clip.id,
            video_path=Path(clip.video_path),
            thumb_path=thumb or Path(clip.video_path),
            title=payload.title or clip.seo_title or clip.title,
            description=payload.description or clip.seo_description or clip.rationale or "AI-generated short",
            duration_seconds=clip.end_time - clip.start_time,
        )
    except cloud_storage_service.PublishError as exc:
        raise HTTPException(status_code=502, detail={"error": "PUBLISH_FAILED", "message": str(exc)})

    record = PublishRecord(
        clip_id=clip.id,
        provider="r2",
        video_url=urls["video_url"],
        thumb_url=urls["thumb_url"],
        page_url=urls["page_url"],
        html=urls["html"],
        title=payload.title or clip.seo_title or clip.title,
        description=payload.description or clip.seo_description or clip.rationale or "AI-generated short",
    )
    with new_session() as session:
        session.add(record)
        session.commit()
        session.refresh(record)
        return {"publish_id": record.id, **{k: v for k, v in urls.items() if k != "html"}}


@app.get("/api/publish")
def publish_history() -> List[Dict[str, Any]]:
    with new_session() as session:
        records = session.query(PublishRecord).order_by(PublishRecord.created_at.desc()).limit(50).all()
        return [
            {
                "id": r.id, "clip_id": r.clip_id, "provider": r.provider,
                "video_url": r.video_url, "thumb_url": r.thumb_url,
                "page_url": r.page_url, "title": r.title,
                "created_at": r.created_at.isoformat(),
            }
            for r in records
        ]


@app.get("/api/publish/{publish_id}/html")
def publish_html(publish_id: str) -> Dict[str, Any]:
    with new_session() as session:
        record = session.get(PublishRecord, publish_id)
        if record is None:
            raise HTTPException(status_code=404, detail={"error": "NOT_FOUND", "message": "Publish record not found."})
        return {"id": record.id, "html": record.html}


# ---------------------------------------------------------------------------
# Media streaming (HTTP range support so <video> can seek)
# ---------------------------------------------------------------------------


def _range_response(path: Path, request: Request, media_type: str) -> StreamingResponse:
    file_size = path.stat().st_size
    range_header = request.headers.get("range")
    chunk = 64 * 1024

    if range_header:
        import re as _re

        match = _re.search(r"bytes=(\d*)-(\d*)", range_header)
        if match:
            start = int(match.group(1)) if match.group(1) else 0
            end = int(match.group(2)) if match.group(2) else min(start + chunk * 32, file_size - 1)
            end = min(end, file_size - 1)
            if start > end or start >= file_size:
                return StreamingResponse(
                    iter([]), status_code=416,
                    headers={"Content-Range": f"bytes */{file_size}"},
                )

            def iterator() -> Iterator[bytes]:
                with open(path, "rb") as handle:
                    handle.seek(start)
                    remaining = end - start + 1
                    while remaining > 0:
                        data = handle.read(min(chunk, remaining))
                        if not data:
                            break
                        remaining -= len(data)
                        yield data

            return StreamingResponse(
                iterator(), status_code=206, media_type=media_type,
                headers={
                    "Content-Range": f"bytes {start}-{end}/{file_size}",
                    "Accept-Ranges": "bytes",
                    "Content-Length": str(end - start + 1),
                },
            )

    def full_iterator() -> Iterator[bytes]:
        with open(path, "rb") as handle:
            while True:
                data = handle.read(chunk)
                if not data:
                    break
                yield data

    return StreamingResponse(
        full_iterator(), media_type=media_type,
        headers={"Accept-Ranges": "bytes", "Content-Length": str(file_size)},
    )


@app.get("/api/projects/{project_id}/source/stream")
def stream_project_source(project_id: str, request: Request):
    """Stream a local project source for the in-progress analysis preview."""
    project = get_project(project_id)
    source = Path(project.source_value) if project is not None else None
    if source is None or not source.is_file():
        raise HTTPException(
            status_code=404,
            detail={"error": "NOT_FOUND", "message": "Local source preview is not available."},
        )
    media_types = {
        ".webm": "video/webm",
        ".mov": "video/quicktime",
        ".m4v": "video/mp4",
    }
    return _range_response(source, request, media_types.get(source.suffix.lower(), "video/mp4"))


@app.get("/api/clips/{clip_id}/stream")
def stream_clip(clip_id: str, request: Request):
    clip = get_clip(clip_id)
    if clip is None or not clip.video_path or not Path(clip.video_path).is_file():
        raise HTTPException(status_code=404, detail={"error": "NOT_FOUND", "message": "Clip media not found."})
    return _range_response(Path(clip.video_path), request, "video/mp4")


@app.get("/api/clips/{clip_id}/download")
def download_clip(clip_id: str):
    from fastapi.responses import FileResponse

    clip = get_clip(clip_id)
    if clip is None or not clip.video_path or not Path(clip.video_path).is_file():
        raise HTTPException(status_code=404, detail={"error": "NOT_FOUND", "message": "Clip media not found."})
    src = Path(clip.video_path)
    filename = video_renderer.sanitize_clip_filename(clip.title, fallback=src.stem)
    ascii_stem = Path(filename).stem.encode("ascii", "ignore").decode("ascii").strip(" .") or f"clip_{clip.id[:8]}"
    ascii_name = f"{ascii_stem}.mp4"
    return FileResponse(
        src,
        media_type="video/mp4",
        headers={
            "Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"
        },
    )


@app.post("/api/clips/{clip_id}/save", dependencies=[Depends(require_license)])
def save_clip_copy(clip_id: str, payload: ClipSaveRequest) -> Dict[str, Any]:
    clip = get_clip(clip_id)
    if clip is None or not clip.video_path or not Path(clip.video_path).is_file():
        raise HTTPException(status_code=404, detail={"error": "NOT_FOUND", "message": "Clip media not found."})
    src = Path(clip.video_path)
    raw_dest = payload.destination.strip()
    if not raw_dest:
        raise HTTPException(status_code=400, detail={"error": "INVALID_DESTINATION", "message": "Choose a destination path."})
    dest = Path(raw_dest).expanduser()
    filename = video_renderer.sanitize_clip_filename(clip.title, fallback=f"clip_{clip.id[:8]}")
    if dest.exists() and dest.is_dir():
        dest = dest / filename
    elif not dest.suffix:
        dest = dest.with_suffix(".mp4")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.resolve() != src.resolve():
            shutil.copy2(src, dest)
    except OSError as exc:
        raise HTTPException(status_code=400, detail={"error": "SAVE_FAILED", "message": f"Could not save short: {exc}"}) from exc
    return {"saved_path": str(dest), "filename": dest.name}


@app.post("/api/source/preview-frame", dependencies=[Depends(require_license)])
def preview_source_frame(payload: SourcePreviewRequest) -> Dict[str, Any]:
    source_value = payload.source_value.strip()
    if payload.source_type == "url" and not video_renderer.is_url(source_value):
        raise HTTPException(status_code=422, detail={"error": "INVALID_URL", "message": "Source must be an http(s) URL."})
    if payload.source_type == "file" and not Path(source_value).is_file():
        raise HTTPException(status_code=422, detail={"error": "FILE_NOT_FOUND", "message": f"File not found: {source_value}"})
    try:
        return video_renderer.extract_preview_frame(
            payload.source_type, source_value, at_seconds=payload.at_seconds
        )
    except video_renderer.RenderError as exc:
        raise HTTPException(status_code=400, detail={"error": "PREVIEW_FAILED", "message": str(exc)}) from exc


@app.post("/api/source/detect-facecam", dependencies=[Depends(require_license)])
def detect_source_facecam(payload: DetectFacecamRequest) -> Dict[str, Any]:
    box = face_tracker.detect_facecam_box_from_data_url(payload.image_data_url)
    return {"facecam": box}


@app.get("/api/clips/{clip_id}/captions", dependencies=[Depends(require_license)])
def get_clip_captions(clip_id: str) -> Dict[str, Any]:
    clip = get_clip(clip_id)
    if clip is None:
        raise HTTPException(status_code=404, detail={"error": "NOT_FOUND", "message": "Clip not found."})
    project = get_project(clip.project_id)
    if project is None:
        raise HTTPException(status_code=404, detail={"error": "NOT_FOUND", "message": "Project not found."})

    words: List[Dict[str, Any]]
    if clip.custom_words_json:
        try:
            words = json.loads(clip.custom_words_json)
        except json.JSONDecodeError:
            words = []
    else:
        transcript_words: List[Dict[str, Any]] = []
        if project.transcript_json:
            try:
                transcript_words = json.loads(project.transcript_json).get("words", [])
            except json.JSONDecodeError:
                transcript_words = []
        words = subtitle_service.clip_words(transcript_words, clip.start_time, clip.end_time)

    crop_cfg = _parse_json_dict(clip.crop_config_json) or _parse_json_dict(project.crop_config_json)
    caption_cfg = _parse_json_dict(clip.caption_config_json) or _parse_json_dict(project.caption_config_json)
    return {
        "clip_id": clip.id,
        "source_type": project.source_type,
        "source_value": project.source_value,
        "start_time": clip.start_time,
        "end_time": clip.end_time,
        "output_format": project.output_format,
        "layout_type": clip.layout_type,
        "words": words,
        "crop_config": crop_cfg,
        "caption_config": caption_cfg,
    }


@app.post("/api/clips/{clip_id}/seo", dependencies=[Depends(require_license)])
def refresh_clip_seo(clip_id: str) -> Dict[str, Any]:
    clip = get_clip(clip_id)
    if clip is None:
        raise HTTPException(status_code=404, detail={"error": "NOT_FOUND", "message": "Clip not found."})
    project = get_project(clip.project_id)
    transcript_obj: Optional[Dict[str, Any]] = None
    if project and project.transcript_json:
        try:
            transcript_obj = json.loads(project.transcript_json)
        except json.JSONDecodeError:
            transcript_obj = None
    excerpt = highlight_service.clip_transcript_excerpt(transcript_obj or {}, clip.start_time, clip.end_time)
    seo_title, seo_description = highlight_service.generate_clip_seo(
        clip.title, clip.rationale, excerpt
    )
    update_clip(clip_id, seo_title=seo_title, seo_description=seo_description)
    updated = get_clip(clip_id)
    return _enrich_clip_seo(updated.model_dump(mode="json") if updated else clip.model_dump(mode="json"), transcript_obj)


@app.get("/api/clips/{clip_id}/thumb")
def clip_thumb(clip_id: str):
    from fastapi.responses import FileResponse

    clip = get_clip(clip_id)
    if clip is None or not clip.thumb_path or not Path(clip.thumb_path).is_file():
        raise HTTPException(status_code=404, detail={"error": "NOT_FOUND", "message": "Thumbnail not found."})
    return FileResponse(Path(clip.thumb_path), media_type="image/webp")


@app.get("/api/jobs/{job_id}/result/stream")
def job_result_stream(job_id: str, request: Request):
    job = jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail={"error": "NOT_FOUND", "message": "Job not found."})
    # Result paths are produced server-side only; never accept client paths.
    for event in job.events:
        if event.get("type") == "done" and isinstance(event.get("result"), dict):
            video_path = event["result"].get("video_path")
            if video_path and Path(video_path).is_file():
                return _range_response(Path(video_path), request, "video/mp4")
    raise HTTPException(status_code=404, detail={"error": "NOT_FOUND", "message": "Job has no downloadable result yet."})


# ---------------------------------------------------------------------------
# SSE job events
# ---------------------------------------------------------------------------


def _sse_format(event: Dict[str, Any]) -> str:
    return f"id: {event['event_id']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"


@app.get("/api/jobs/{job_id}/events")
def job_events(job_id: str, request: Request):
    job = jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail={"error": "NOT_FOUND", "message": "Job not found."})

    try:
        # EventSource supplies Last-Event-ID on native reconnects. The query
        # cursor also supports the frontend's explicit reconnect/backoff path.
        cursors = (
            int(request.query_params.get("after_event_id", "0")),
            int(request.headers.get("last-event-id", "0")),
        )
        cursor = max(cursors)
        with job.lock:
            valid_cursor = min(cursors) >= 0 and cursor <= len(job.events)
        if not valid_cursor:
            raise ValueError
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid job event cursor.")

    def generator() -> Iterator[str]:
        for event in job.iter_events(cursor):
            yield _sse_format(event) if event is not None else ": keep-alive\n\n"

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(description="ElectroShorts engine")
    parser.add_argument("--host", default=config.DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=config.DEFAULT_PORT)
    parser.add_argument("--self-test-face-tracking", action="store_true")
    args = parser.parse_args()

    if args.host != "127.0.0.1":
        parser.error("The desktop engine must bind to 127.0.0.1")
    if config.PACKAGED and not config.ENGINE_TOKEN and not args.self_test_face_tracking:
        parser.error("Start the engine through the ElectroShorts desktop application")
    expected_version = __import__("os").environ.get("ELECTRO_APP_VERSION")
    if expected_version and expected_version != config.APP_VERSION:
        parser.error("Desktop and engine versions do not match; reinstall the application")

    config.ensure_dirs()
    if args.self_test_face_tracking:
        result = face_tracker.availability(refresh=True)
        print(json.dumps(result), flush=True)
        raise SystemExit(0 if result["available"] else 1)
    import uvicorn

    uvicorn.run(app, host=args.host, port=args.port, log_level="info", access_log=False)


if __name__ == "__main__":
    main()
