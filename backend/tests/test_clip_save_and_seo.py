from __future__ import annotations

import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import app as engine_app
import config
import database
from database import Clip, Project
from services import highlight_service, video_renderer


def _write_file(path: Path, data: bytes = b"fixture-mp4") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class ClipSaveSeoAndFilenameTests(unittest.TestCase):
    def test_sanitize_clip_filename_and_resolve_collision(self) -> None:
        self.assertEqual(
            video_renderer.sanitize_clip_filename('01 · Wild: <GTA 6>? /Chaos* | "Test"'),
            "01 · Wild GTA 6 Chaos Test.mp4",
        )
        self.assertEqual(video_renderer.sanitize_clip_filename("CON"), "CON_clip.mp4")
        long_stem = "A" * 160
        trimmed = video_renderer.sanitize_clip_filename(long_stem)
        self.assertTrue(trimmed.endswith(".mp4"))
        self.assertLessEqual(len(Path(trimmed).stem), 120)

        with tempfile.TemporaryDirectory() as folder:
            out_dir = Path(folder)
            reserved: set[str] = set()
            first = video_renderer.resolve_clip_output_path(
                out_dir, "01 · Epic Moment", "clip-1", reserved_paths=reserved
            )
            self.assertEqual(first.name, "01 · Epic Moment.mp4")
            first.write_bytes(b"mp4-1")

            second = video_renderer.resolve_clip_output_path(
                out_dir, "01 · Epic Moment", "clip-2", reserved_paths=reserved
            )
            self.assertEqual(second.name, "01 · Epic Moment (2).mp4")

            rerender_same = video_renderer.resolve_clip_output_path(
                out_dir,
                "01 · Epic Moment",
                "clip-1",
                existing_path=str(first),
            )
            self.assertEqual(rerender_same.resolve(), first.resolve())

    def test_pipeline_saves_clips_named_by_title_with_seo_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            root = Path(folder)
            source = _write_file(root / "source.mp4")
            project = Project(
                id="project-titles",
                source_type="file",
                source_value=str(source),
                output_format="9:16",
                output_width=1080,
                output_height=1920,
            )
            clips: dict[str, Clip] = {}
            reserved: list[str] = []

            def create_clip(**values):
                clip = Clip(id=f"clip-{len(clips) + 1}", **values)
                clips[clip.id] = clip
                return clip

            def update_clip(clip_id: str, **values):
                for key, value in values.items():
                    setattr(clips[clip_id], key, value)

            def render_clip(_src, output, _plan, **_kwargs):
                Path(output).parent.mkdir(parents=True, exist_ok=True)
                Path(output).write_bytes(b"rendered-mp4")
                reserved.append(str(output))
                return Path(output)

            proposals = [
                {
                    "title": "Money Secret: Never Do This!",
                    "seo_title": "The #1 Money Secret Nobody Tells You",
                    "seo_description": "Avoid this hidden money trap today.\n\n#Money #Shorts",
                    "start_time": 0.0,
                    "end_time": 22.0,
                    "hook_score": 94,
                    "rationale": "Strong curiosity gap.",
                    "layout_type": "solo",
                    "detection_provider": "Gemini AI (Cloud)",
                }
            ]
            transcript = {
                "language": "en",
                "segments": [{"start": 0.0, "end": 22.0, "text": "Here is the money secret nobody tells you."}],
                "words": [
                    {"word": "Here", "start": 0.0, "end": 0.4},
                    {"word": "is", "start": 0.5, "end": 0.8},
                ],
            }

            stack.enter_context(patch.object(engine_app, "get_project", return_value=project))
            stack.enter_context(patch.object(engine_app, "create_clip", side_effect=create_clip))
            stack.enter_context(patch.object(engine_app, "update_clip", side_effect=update_clip))
            stack.enter_context(patch.object(engine_app, "get_clip", side_effect=lambda cid: clips.get(cid)))
            stack.enter_context(patch.object(engine_app, "update_project"))
            stack.enter_context(patch.object(engine_app.config, "resolve_clip_dir", side_effect=lambda _p, c: root / "work" / c))
            stack.enter_context(patch.object(engine_app.config, "output_dir", return_value=root / "output"))
            stack.enter_context(patch.object(engine_app.config, "get_setting", side_effect=lambda _k, d="": d))
            stack.enter_context(patch.object(engine_app.video_renderer, "probe_video", return_value={"duration": 30.0, "width": 1280, "height": 720, "fps": 30.0}))
            stack.enter_context(patch.object(engine_app.transcription_service, "transcribe", return_value=transcript))
            stack.enter_context(patch.object(engine_app.highlight_service, "detect_highlights", return_value=proposals))
            stack.enter_context(patch.object(engine_app.face_tracker, "track_clip", return_value={
                "layout": "solo", "source": {"w": 1280, "h": 720}, "crop": {"w": 405.0, "h": 720.0, "axis": "x"}, "solo": {"series": [[0.0, 0.5]]},
            }))
            stack.enter_context(patch.object(engine_app.subtitle_service, "build_ass", side_effect=lambda _w, p, **_k: _write_file(Path(p), b"[Script Info]")))
            stack.enter_context(patch.object(engine_app.video_renderer, "render_clip", side_effect=render_clip))
            stack.enter_context(patch.object(engine_app.video_renderer, "extract_thumbnail", side_effect=lambda _s, p, **_k: _write_file(Path(p), b"webp")))

            options = engine_app.ProjectCreateRequest(source_type="file", source_value=str(source))
            engine_app.run_ingest_pipeline(engine_app.Job("job-titles", "pipeline"), project.id, options)

            rendered_clip = clips["clip-1"]
            expected_name = "01 · Money Secret Never Do This!.mp4"
            self.assertEqual(Path(rendered_clip.video_path).name, expected_name)
            self.assertTrue(Path(rendered_clip.video_path).is_file())
            self.assertEqual(rendered_clip.seo_title, "The #1 Money Secret Nobody Tells You")
            self.assertIn("#Shorts", rendered_clip.seo_description)

    def test_settings_output_dir_and_clip_save_download_and_seo_routes(self) -> None:
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            root = Path(folder)
            db_file = root / "test.db"
            default_projects = root / "default_projects"
            custom_output = root / "custom_shorts"
            settings_vault = root / ".settings_vault"
            bad_file = _write_file(root / "not_a_directory.txt", b"x")

            stack.enter_context(patch.object(config, "ELECTRO_HOME", root))
            stack.enter_context(patch.object(config, "RUNTIME_HOME", root))
            stack.enter_context(patch.object(config, "PROJECTS_DIR", default_projects))
            stack.enter_context(patch.object(config, "WORK_DIR", root / "work"))
            stack.enter_context(patch.object(config, "CACHE_DIR", root / "cache"))
            stack.enter_context(patch.object(config, "LOGS_DIR", root / "logs"))
            stack.enter_context(patch.object(config, "THUMBS_DIR", root / "thumbs"))
            stack.enter_context(patch.object(config, "DB_PATH", db_file))
            stack.enter_context(patch.object(config, "SETTINGS_VAULT_PATH", settings_vault))
            stack.enter_context(patch.object(config, "ENGINE_TOKEN", ""))
            stack.enter_context(patch.object(config, "PACKAGED", False))
            stack.enter_context(patch.object(database, "_engine", None))
            stack.enter_context(patch.object(config, "_vault_cache", None))
            stack.enter_context(patch.object(engine_app.licensing_service, "is_licensed", return_value=True))
            stack.callback(lambda: database._engine.dispose() if database._engine is not None else None)
            database.init_db()

            client = TestClient(engine_app.app)

            # 1. Editable output_dir in settings + invalid file rejection + default reset
            res = client.post("/api/settings", json={"values": {"output_dir": str(custom_output)}})
            self.assertEqual(res.status_code, 200)
            self.assertEqual(Path(res.json()["output_dir"]).resolve(), custom_output.resolve())
            self.assertTrue(custom_output.is_dir())

            bad = client.post("/api/settings", json={"values": {"output_dir": str(bad_file)}})
            self.assertEqual(bad.status_code, 400)

            reset = client.post("/api/settings", json={"values": {"output_dir": ""}})
            self.assertEqual(reset.status_code, 200)
            self.assertEqual(Path(reset.json()["output_dir"]).resolve(), default_projects.resolve())

            # 2. Seed historical project & clip (without stored seo_title/seo_description)
            proj = database.create_project(
                id="proj-hist",
                title="History Video",
                source_type="file",
                source_value=str(root / "video.mp4"),
                status="ready",
                transcript_json=json.dumps({
                    "segments": [{"start": 10.0, "end": 35.0, "text": "Build an unstoppable workflow right now."}],
                    "words": [],
                }),
            )
            clip_file = _write_file(default_projects / proj.id / "01 · Unstoppable Workflow.mp4", b"video-payload-123")
            clip = database.create_clip(
                id="clip-hist",
                project_id=proj.id,
                title="01 · पैसा लूटने Workflow",
                start_time=10.0,
                end_time=35.0,
                hook_score=91,
                rationale="Actionable hook.",
                status="ready",
                video_path=str(clip_file),
            )

            # GET /api/projects/{id} enriches missing SEO fields for legacy clips
            detail = client.get(f"/api/projects/{proj.id}")
            self.assertEqual(detail.status_code, 200)
            returned_clip = detail.json()["clips"][0]
            self.assertTrue(returned_clip["seo_title"])
            self.assertIn("unstoppable workflow", returned_clip["seo_description"].lower())

            # POST /api/clips/{id}/seo persists regenerated SEO metadata
            with patch.object(highlight_service.config, "get_setting", side_effect=lambda _k, d="": d):
                refreshed = client.post(f"/api/clips/{clip.id}/seo")
            self.assertEqual(refreshed.status_code, 200)
            self.assertTrue(refreshed.json()["seo_title"])
            self.assertTrue(refreshed.json()["seo_description"])

            # POST /api/clips/{id}/save copies short to any user-chosen path
            save_dest = root / "anywhere" / "My Custom Short Name.mp4"
            saved = client.post(f"/api/clips/{clip.id}/save", json={"destination": str(save_dest)})
            self.assertEqual(saved.status_code, 200)
            self.assertEqual(save_dest.read_bytes(), b"video-payload-123")

            # GET /api/clips/{id}/download returns attachment with title filename & safe ASCII fallback
            dl = client.get(f"/api/clips/{clip.id}/download")
            self.assertEqual(dl.status_code, 200)
            self.assertEqual(dl.content, b"video-payload-123")
            disposition = dl.headers.get("content-disposition", "")
            self.assertIn("attachment;", disposition)
            self.assertIn("Workflow.mp4", disposition)
            self.assertIn("filename*=UTF-8''", disposition)


if __name__ == "__main__":
    unittest.main()
