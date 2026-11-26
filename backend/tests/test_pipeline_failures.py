from __future__ import annotations

import copy
import sys
import tempfile
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
from database import Clip, Project


PLAN = {"layout": "solo", "source": {"w": 1280, "h": 720},
        "crop": {"w": 405, "h": 720, "axis": "x"}, "solo": {"series": [[0, 0.5]]}}


class PipelineFailureTests(unittest.TestCase):
    def test_project_status_recovers_after_successful_retry(self):
        project = Project(id="retry", status="partial", error="1 failed")
        with (
            patch.object(app, "get_project", return_value=project),
            patch.object(app, "list_clips", return_value=[Clip(project_id="retry", status="ready")]),
            patch.object(app, "update_project") as update,
        ):
            app.refresh_project_clip_status("retry")
        update.assert_called_once_with("retry", status="ready", error="")

    def test_rerender_failure_is_persisted_and_emitted_before_terminal_error(self):
        clip = Clip(id="retry-clip", project_id="retry", status="queued")
        def update(_id, **fields):
            for key, value in fields.items():
                setattr(clip, key, value)
        def fail(_job, _clip_id):
            raise app.RenderJobError("Invalid crop plan")
        with (
            patch.object(app, "update_clip", side_effect=update),
            patch.object(app, "get_clip", return_value=clip),
            patch.object(app, "refresh_project_clip_status") as refresh,
        ):
            job = app.run_job("render", fail, clip.id)
            self.assertTrue(job.done.wait(timeout=3))
        self.assertEqual([e["type"] for e in job.events], ["clip", "error"])
        self.assertEqual(job.events[0]["clip"]["status"], "error")
        self.assertEqual(clip.error, "Invalid crop plan")
        refresh.assert_called_once_with("retry")

    def run_pipeline(self, failure="", mode="offline", all_fail=False, full_recovery=False):
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            source = root / "source.mp4"
            source.write_bytes(b"fixture")
            project = Project(id="project-test", source_type="url" if mode == "fast_cloud" else "file",
                              source_value="https://example.test/video" if mode == "fast_cloud" else str(source))
            clips = {}
            def create_clip(**values):
                clip = Clip(id=f"clip-{len(clips)}", **values)
                clips[clip.id] = clip
                return clip
            def update_clip(clip_id, **values):
                for key, value in values.items():
                    setattr(clips[clip_id], key, value)
            def update_project(_project_id, **values):
                for key, value in values.items():
                    setattr(project, key, value)
            def intercept(name, good_value):
                calls = 0
                lock = threading.Lock()
                def operation(*args, **kwargs):
                    nonlocal calls
                    with lock:
                        calls += 1
                        hit = calls == 1 or all_fail
                    if failure == name and hit:
                        if name == "plan":
                            return {"layout": "solo"}  # detector succeeded but its plan is malformed
                        raise app.video_renderer.RenderError(f"Injected {name} failure")
                    return good_value(*args, **kwargs) if callable(good_value) else copy.deepcopy(good_value)
                return operation
            def write_output(_source, path, *_args, **_kwargs):
                Path(path).parent.mkdir(parents=True, exist_ok=True)
                Path(path).write_bytes(b"rendered")
                return Path(path)

            def mock(obj, name, **kwargs):
                return stack.enter_context(patch.object(obj, name, **kwargs))

            mock(app, "get_project", return_value=project)
            mock(app, "create_clip", side_effect=create_clip)
            mock(app, "get_clip", side_effect=clips.get)
            mock(app, "update_clip", side_effect=update_clip)
            mock(app, "update_project", side_effect=update_project)
            mock(app.config, "get_setting", side_effect=lambda key, default="": default)
            mock(app.config, "resolve_clip_dir", side_effect=lambda _p, c: root / c)
            mock(app.config, "resolve_project_dir", return_value=root)
            mock(app.config, "output_dir", return_value=root / "output")
            metadata = {"duration": 180, "width": 1280, "height": 720, "fps": 30}
            mock(app.video_renderer, "probe_video", return_value=metadata)
            mock(app.video_renderer, "probe_url", return_value=metadata)
            mock(app.video_renderer, "download_audio_for_transcription", return_value=str(source))
            section = mock(app.video_renderer, "download_clip_section", side_effect=intercept("download", lambda _u, start, end, *_a, **_k: (str(source), start - 3, end + 3)))
            full = mock(app.video_renderer, "download_url", side_effect=app.video_renderer.RenderError("full download failed") if failure == "download" and not full_recovery else None, return_value=str(source))
            mock(app.ffmpeg_locator, "ffmpeg", return_value="ffmpeg.exe")
            transcript = {"language": "en", "words": [], "segments": []}
            mock(app.transcription_service, "transcribe", return_value=transcript)
            highlights = mock(app.highlight_service, "detect_highlights", return_value=[
                {"title": f"Clip {i}", "start_time": i * 30, "end_time": i * 30 + 20,
                 "hook_score": 90 - i, "rationale": "Test", "layout_type": "solo"} for i in range(3)
            ])
            mock(app.face_tracker, "track_clip", side_effect=intercept("plan", PLAN))
            mock(app.subtitle_service, "build_ass", side_effect=intercept("subtitle", lambda _words, path, **_k: path))
            mock(app.subtitle_service, "clip_words", return_value=[])
            render = mock(app.video_renderer, "render_clip", side_effect=intercept("render", write_output))
            mock(app.video_renderer, "extract_thumbnail", side_effect=intercept("thumbnail", write_output))
            job = app.Job("failure-test", "pipeline")
            options = app.ProjectCreateRequest(source_type=project.source_type, source_value=project.source_value,
                                               processing_mode=mode, priority_clip_count=3)
            try:
                result = app.run_ingest_pipeline(job, project.id, options)
                app.jobs.finish(job, result=result)
            except app.RenderJobError as exc:
                app.jobs.finish(job, error=str(exc))
                result = None
            highlights.assert_called_once()
            self.assertEqual(highlights.call_args.kwargs["processing_mode"], mode)
            return project, clips, job, result, render.call_count, section.call_count, full.call_count

    def test_each_clip_failure_is_visible_and_remaining_clips_finish(self):
        for failure in ("plan", "subtitle", "render", "thumbnail", "download"):
            with self.subTest(failure=failure):
                project, clips, job, result, *_ = self.run_pipeline(failure, "fast_cloud" if failure == "download" else "offline")
                self.assertEqual(sorted(c.status for c in clips.values()), ["error", "ready", "ready"])
                self.assertEqual(project.status, "partial")
                self.assertEqual((result["ready_clips"], result["failed_clips"], result["total_clips"]), (2, 1, 3))
                self.assertFalse(result["priority_complete"])
                failures = [e for e in job.events if e["type"] == "clip" and e["clip"]["status"] == "error"]
                self.assertEqual(len(failures), 1)
                self.assertTrue(failures[0]["clip"]["error"])
                self.assertEqual(job.events[-1]["type"], "done")
                self.assertEqual(job.events[-1]["failed_clips"], 1)

    def test_all_failed_clips_finish_with_error_and_no_queued_cards(self):
        project, clips, job, result, *_ = self.run_pipeline("plan", all_fail=True)
        self.assertIsNone(result)
        self.assertEqual(project.status, "error")
        self.assertTrue(all(c.status == "error" for c in clips.values()))
        self.assertEqual((job.events[-1]["type"], job.events[-1]["failed_clips"]), ("error", 3))

    def test_no_failures_preserve_successful_batch(self):
        project, clips, job, result, renders, *_ = self.run_pipeline()
        self.assertEqual(project.status, "ready")
        self.assertEqual(renders, 3)
        self.assertEqual((result["ready_clips"], result["failed_clips"]), (3, 0))
        self.assertTrue(all(c.status == "ready" and not c.error for c in clips.values()))

    def test_full_source_fallback_is_attempted_once_when_downloads_fail(self):
        _, clips, _, _, _, sections, full = self.run_pipeline("download", mode="fast_cloud", all_fail=True)
        self.assertEqual((sections, full), (3, 1))
        self.assertTrue(all(c.status == "error" for c in clips.values()))

    def test_successful_full_source_fallback_is_shared_by_remaining_clips(self):
        project, clips, _, _, renders, sections, full = self.run_pipeline("download", mode="fast_cloud", full_recovery=True)
        self.assertEqual((renders, sections, full), (3, 1, 1))
        self.assertEqual(project.status, "ready")
        self.assertTrue(all(c.status == "ready" for c in clips.values()))


if __name__ == "__main__":
    unittest.main()
