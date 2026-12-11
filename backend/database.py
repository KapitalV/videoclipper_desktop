"""SQLite persistence for ElectroShorts (projects, clips, jobs, publishes).

Uses SQLModel on an embedded SQLite database at
%APPDATA%/ElectroShorts/electroshorts.db.
"""
from __future__ import annotations

import datetime
import uuid
from typing import List, Optional

from sqlmodel import Field, SQLModel, Session, create_engine, select

import config


def _uid() -> str:
    return uuid.uuid4().hex


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


class Project(SQLModel, table=True):
    id: str = Field(default_factory=_uid, primary_key=True)
    title: str = "Untitled"
    source_type: str = "file"  # file | url
    source_value: str = ""
    status: str = "created"    # created | transcribing | analyzing | rendering | ready | partial | error
    duration: float = 0.0
    output_format: str = "9:16"
    output_width: int = 1080
    output_height: int = 1920
    processing_seconds: float = 0.0
    processing_started_at: Optional[datetime.datetime] = None
    completed_at: Optional[datetime.datetime] = None
    language: str = ""
    transcript_json: str = ""  # {"words": [...], "segments": [...]}
    crop_config_json: str = ""
    caption_config_json: str = ""
    error: str = ""
    created_at: datetime.datetime = Field(default_factory=_utcnow)


class Clip(SQLModel, table=True):
    id: str = Field(default_factory=_uid, primary_key=True)
    project_id: str = Field(index=True, foreign_key="project.id")
    title: str = "Clip"
    start_time: float = 0.0
    end_time: float = 0.0
    hook_score: int = 0
    rationale: str = ""
    detection_provider: str = ""
    layout_type: str = "solo"  # solo | split
    output_format: str = "9:16"
    status: str = "queued"     # queued | tracking | rendering | ready | error
    video_path: str = ""
    thumb_path: str = ""
    subtitle_path: str = ""
    crop_plan_json: str = ""
    crop_config_json: str = ""
    caption_config_json: str = ""
    custom_words_json: str = ""
    seo_title: str = ""
    seo_description: str = ""
    error: str = ""
    created_at: datetime.datetime = Field(default_factory=_utcnow)


class RenderJob(SQLModel, table=True):
    id: str = Field(default_factory=_uid, primary_key=True)
    kind: str = "pipeline"     # pipeline | render | ugc | dubbing | publish
    status: str = "running"    # running | done | error | cancelled
    progress: float = 0.0
    stage: str = ""
    message: str = ""
    result_json: str = ""
    created_at: datetime.datetime = Field(default_factory=_utcnow)


class PublishRecord(SQLModel, table=True):
    id: str = Field(default_factory=_uid, primary_key=True)
    clip_id: str = Field(index=True, foreign_key="clip.id")
    provider: str = "r2"       # r2 | s3
    video_url: str = ""
    thumb_url: str = ""
    page_url: str = ""
    html: str = ""
    title: str = ""
    description: str = ""
    created_at: datetime.datetime = Field(default_factory=_utcnow)


_engine = None


def get_engine():
    global _engine
    if _engine is None:
        config.ensure_dirs()
        _engine = create_engine(
            f"sqlite:///{config.DB_PATH}",
            echo=False,
            connect_args={"check_same_thread": False, "timeout": 30.0},
        )
    return _engine


def init_db() -> None:
    engine = get_engine()
    with engine.begin() as connection:
        connection.exec_driver_sql("PRAGMA journal_mode=WAL")
        connection.exec_driver_sql("PRAGMA synchronous=NORMAL")
    SQLModel.metadata.create_all(engine)

    # SQLModel's create_all creates new tables but does not add columns to an
    # existing SQLite database. Keep this additive migration small and safe so
    # users retain their project history when upgrading.
    additions = {
        "project": {
            "output_format": "TEXT NOT NULL DEFAULT '9:16'",
            "output_width": "INTEGER NOT NULL DEFAULT 1080",
            "output_height": "INTEGER NOT NULL DEFAULT 1920",
            "processing_seconds": "FLOAT NOT NULL DEFAULT 0",
            "processing_started_at": "DATETIME",
            "completed_at": "DATETIME",
            "crop_config_json": "TEXT NOT NULL DEFAULT ''",
            "caption_config_json": "TEXT NOT NULL DEFAULT ''",
        },
        "clip": {
            "output_format": "TEXT NOT NULL DEFAULT '9:16'",
            "detection_provider": "TEXT NOT NULL DEFAULT ''",
            "crop_config_json": "TEXT NOT NULL DEFAULT ''",
            "caption_config_json": "TEXT NOT NULL DEFAULT ''",
            "custom_words_json": "TEXT NOT NULL DEFAULT ''",
            "seo_title": "TEXT NOT NULL DEFAULT ''",
            "seo_description": "TEXT NOT NULL DEFAULT ''",
        },
        "publishrecord": {
            "description": "TEXT NOT NULL DEFAULT ''",
        },
    }
    with engine.begin() as connection:
        for table, columns in additions.items():
            existing = {
                str(row[1])
                for row in connection.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()
            }
            for column, definition in columns.items():
                if column not in existing:
                    connection.exec_driver_sql(
                        f"ALTER TABLE {table} ADD COLUMN {column} {definition}"
                    )


def new_session() -> Session:
    return Session(get_engine())


# ---------------------------------------------------------------------------
# Small typed helpers used across services
# ---------------------------------------------------------------------------


def create_project(**kwargs) -> Project:
    project = Project(**kwargs)
    with new_session() as session:
        session.add(project)
        session.commit()
        session.refresh(project)
        return project


def update_project(project_id: str, **fields) -> None:
    with new_session() as session:
        project = session.get(Project, project_id)
        if project is None:
            return
        for key, value in fields.items():
            setattr(project, key, value)
        session.add(project)
        session.commit()


def get_project(project_id: str) -> Optional[Project]:
    with new_session() as session:
        return session.get(Project, project_id)


def list_projects() -> List[Project]:
    with new_session() as session:
        statement = select(Project).order_by(Project.created_at.desc())
        return list(session.exec(statement).all())


def create_clip(**kwargs) -> Clip:
    clip = Clip(**kwargs)
    with new_session() as session:
        session.add(clip)
        session.commit()
        session.refresh(clip)
        return clip


def update_clip(clip_id: str, **fields) -> None:
    with new_session() as session:
        clip = session.get(Clip, clip_id)
        if clip is None:
            return
        for key, value in fields.items():
            setattr(clip, key, value)
        session.add(clip)
        session.commit()


def get_clip(clip_id: str) -> Optional[Clip]:
    with new_session() as session:
        return session.get(Clip, clip_id)


def list_clips(project_id: str) -> List[Clip]:
    with new_session() as session:
        statement = (
            select(Clip)
            .where(Clip.project_id == project_id)
            .order_by(Clip.start_time.asc())
        )
        return list(session.exec(statement).all())


def delete_project(project_id: str) -> None:
    with new_session() as session:
        for clip in session.exec(select(Clip).where(Clip.project_id == project_id)).all():
            session.delete(clip)
        project = session.get(Project, project_id)
        if project:
            session.delete(project)
        session.commit()
