from __future__ import annotations

import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import app as engine_app
from database import Clip, Project


def _write_media(path: Path, content: bytes = b"media") -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return str(path)


class FastPipelineProgressTests(unittest.TestCase):
    def test_done_event_keeps_progressive_metrics(self) -> None:
        job = engine_app.Job("job-1", "pipeline")
        engine_app.emit_stage(
            job,
            "render",
            "running",
            0.75,
            "2/3 clips ready",
            ready_clips=2,
            total_clips=3,
            priority_complete=False,
            stage_timings={"download": 1.23456},
        )
        engine_app.jobs.finish(
            job,
            result={
                "ready_clips": 3,
                "total_clips": 3,
                "priority_complete": True,
                "stage_timings": {"total": 4.2},
            },
        )

        self.assertEqual(job.events[0]["ready_clips"], 2)
        self.assertEqual(job.events[0]["stage_timings"]["download"], 1.235)
        self.assertEqual(job.events[-1]["ready_clips"], 3)
        self.assertTrue(job.events[-1]["priority_complete"])

    def test_fast_url_ingest_downloads_audio_then_only_clip_sections(self) -> None:
        with tempfile.TemporaryDirectory(dir="D:\\CodexTemp\\electroshorts") as folder:
            root = Path(folder)
            project = Project(
                id="project-fast",
                title="Fast URL",
                source_type="url",
                source_value="https://example.test/video",
            )
            clips: dict[str, Clip] = {}
            updates: list[tuple[str, dict]] = []

            def create_clip(**values):
                clip = Clip(id=f"clip-{len(clips) + 1}", **values)
                clips[clip.id] = clip
                return clip

            def update_clip(clip_id: str, **values):
                updates.append((clip_id, values))
                for key, value in values.items():
                    setattr(clips[clip_id], key, value)

            def download_audio(url, dest_dir, progress_cb=None, **_kwargs):
                del url
                if progress_cb:
                    progress_cb("audio", 1.0)
                return _write_media(Path(dest_dir) / "source-audio.m4a")

            section_calls: list[tuple[float, float]] = []

            def download_section(_url, start, end, output_path, _ffmpeg, progress_cb=None):
                section_calls.append((float(start), float(end)))
                if progress_cb:
                    progress_cb("section", 1.0)
                padded_start = max(0.0, float(start) - 3.0)
                return _write_media(Path(output_path)), padded_start, float(end) + 3.0

            track_calls: list[tuple[str, float, float]] = []

            def track_clip(path, start, end, progress_cb=None):
                track_calls.append((str(path), float(start), float(end)))
                if progress_cb:
                    progress_cb("track", 1.0)
                return {
                    "layout": "solo",
                    "source": {"w": 1280, "h": 720},
                    "crop": {"w": 405.0, "h": 720.0, "axis": "x"},
                    "solo": {"series": [[0.0, 0.5]]},
                }

            def build_ass(_words, path, **_kwargs):
                return Path(_write_media(Path(path), b"[Script Info]"))

            def render_clip(_source, output, _plan, progress_cb=None, **_kwargs):
                if progress_cb:
                    progress_cb("render", 1.0)
                _write_media(Path(output))

            def thumbnail(_source, output, **_kwargs):
                return Path(_write_media(Path(output), b"thumb"))

            proposals = [
                {"title": "Best", "start_time": 60.0, "end_time": 80.0,
                 "hook_score": 95, "rationale": "high", "layout_type": "solo",
                 "detection_provider": "Gemini AI (Cloud)"},
                {"title": "Second", "start_time": 120.0, "end_time": 145.0,
                 "hook_score": 80, "rationale": "next", "layout_type": "solo",
                 "detection_provider": "Gemini AI (Cloud)"},
            ]
            transcript = {
                "language": "en",
                "segments": [{"start": 60.0, "end": 80.0, "text": "hello"}],
                "words": [{"word": "hello", "start": 60.0, "end": 60.4}],
            }
            job = engine_app.Job("job-fast", "pipeline")
            options = engine_app.ProjectCreateRequest(
                source_type="url",
                source_value=project.source_value,
                processing_mode="fast_cloud",
                priority_clip_count=1,
            )

            with ExitStack() as stack:
                stack.enter_context(patch.object(engine_app, "get_project", return_value=project))
                stack.enter_context(patch.object(engine_app, "create_clip", side_effect=create_clip))
                stack.enter_context(patch.object(engine_app, "update_clip", side_effect=update_clip))
                stack.enter_context(patch.object(engine_app, "get_clip", side_effect=lambda clip_id: clips.get(clip_id)))
                stack.enter_context(patch.object(engine_app, "update_project"))
                stack.enter_context(patch.object(engine_app.config, "resolve_project_dir", return_value=root / "project"))
                stack.enter_context(patch.object(engine_app.config, "resolve_clip_dir", side_effect=lambda _p, c: root / c))
                stack.enter_context(patch.object(engine_app.config, "output_dir", return_value=root / "output"))
                stack.enter_context(patch.object(engine_app.config, "get_setting", side_effect=lambda key, default="": default))
                stack.enter_context(patch.object(engine_app.video_renderer, "probe_url", return_value={
                    "duration": 600.0, "width": 1280, "height": 720, "fps": 30.0
                }))
                stack.enter_context(patch.object(engine_app.video_renderer, "download_audio_for_transcription", side_effect=download_audio))
                stack.enter_context(patch.object(engine_app.video_renderer, "download_clip_section", side_effect=download_section))
                full_download = stack.enter_context(patch.object(engine_app.video_renderer, "download_url"))
                stack.enter_context(patch.object(engine_app.video_renderer, "render_clip", side_effect=render_clip))
                stack.enter_context(patch.object(engine_app.video_renderer, "extract_thumbnail", side_effect=thumbnail))
                transcribe = stack.enter_context(patch.object(engine_app.transcription_service, "transcribe", return_value=transcript))
                stack.enter_context(patch.object(engine_app.highlight_service, "detect_highlights", return_value=proposals))
                stack.enter_context(patch.object(engine_app.face_tracker, "track_clip", side_effect=track_clip))
                stack.enter_context(patch.object(engine_app.subtitle_service, "clip_words", return_value=transcript["words"]))
                stack.enter_context(patch.object(engine_app.subtitle_service, "build_ass", side_effect=build_ass))
                stack.enter_context(patch.object(engine_app.ffmpeg_locator, "ffmpeg", return_value="ffmpeg.exe"))
                result = engine_app.run_ingest_pipeline(job, project.id, options)

        full_download.assert_not_called()
        self.assertEqual(section_calls, [(60.0, 80.0), (120.0, 145.0)])
        self.assertCountEqual([(start, end) for _, start, end in track_calls], [(3.0, 23.0), (3.0, 28.0)])
        self.assertEqual(transcribe.call_args.kwargs["processing_mode"], "fast_cloud")
        self.assertEqual(result["ready_clips"], 2)
        self.assertEqual(result["total_clips"], 2)
        self.assertTrue(result["priority_complete"])
        ready_events = [event for event in job.events if event.get("type") == "clip" and event["clip"]["status"] == "ready"]
        self.assertEqual([event["ready_clips"] for event in ready_events], [1, 2])
        self.assertTrue(all("stage_timings" in event for event in ready_events))
        self.assertTrue(any(values.get("status") == "ready" for _, values in updates))
        highlight_done = next(
            event for event in job.events
            if event.get("stage") == "highlights" and event.get("status") == "done"
        )
        self.assertEqual(highlight_done["detection_provider"], "Gemini AI (Cloud)")
        self.assertTrue(all(clip.detection_provider == "Gemini AI (Cloud)" for clip in clips.values()))

    def test_url_rerender_uses_padded_section_and_relative_time(self) -> None:
        with tempfile.TemporaryDirectory(dir="D:\\CodexTemp\\electroshorts") as folder:
            root = Path(folder)
            project = Project(
                id="project-rerender",
                source_type="url",
                source_value="https://example.test/video",
                transcript_json='{"words": []}',
            )
            clip = Clip(
                id="clip-rerender",
                project_id=project.id,
                title="Existing clip",
                start_time=40.0,
                end_time=60.0,
                status="ready",
            )
            ass_path = Path(_write_media(root / "clip" / "karaoke.ass", b"[Script Info]"))
            render_args: list[dict] = []

            def section(_url, _start, _end, output, _ffmpeg, progress_cb=None):
                return _write_media(Path(output)), 37.0, 63.0

            def render(_source, output, _plan, **kwargs):
                render_args.append(kwargs)
                _write_media(Path(output))

            def update(_clip_id, **values):
                for key, value in values.items():
                    setattr(clip, key, value)

            with (
                patch.object(engine_app, "get_clip", return_value=clip),
                patch.object(engine_app, "get_project", return_value=project),
                patch.object(engine_app, "update_clip", side_effect=update),
                patch.object(engine_app.config, "resolve_clip_dir", return_value=root / "clip"),
                patch.object(engine_app.config, "output_dir", return_value=root / "output"),
                patch.object(engine_app.config, "get_setting", side_effect=lambda _key, default="": default),
                patch.object(engine_app.video_renderer, "download_clip_section", side_effect=section) as download,
                patch.object(engine_app.video_renderer, "render_clip", side_effect=render),
                patch.object(engine_app.video_renderer, "extract_thumbnail", side_effect=lambda _s, p, **_k: Path(_write_media(Path(p), b"thumb"))),
                patch.object(engine_app.face_tracker, "track_clip", return_value={
                    "layout": "solo", "source": {"w": 1280, "h": 720},
                    "crop": {"w": 405.0, "h": 720.0, "axis": "x"},
                    "solo": {"series": [[0.0, 0.5]]},
                }) as track,
                patch.object(engine_app.subtitle_service, "clip_words", return_value=[]),
                patch.object(engine_app.subtitle_service, "build_ass", return_value=ass_path),
                patch.object(engine_app.ffmpeg_locator, "ffmpeg", return_value="ffmpeg.exe"),
            ):
                result = engine_app.run_render_only(
                    engine_app.Job("job-rerender", "render"), clip.id, {}
                )

        download.assert_called_once()
        track.assert_called_once_with(str(root / "clip" / "source-section.mp4"), 3.0, 23.0)
        self.assertEqual(render_args[0]["clip_start"], 3.0)
        self.assertEqual(render_args[0]["clip_duration"], 20.0)
        self.assertEqual(result["clip_id"], clip.id)


if __name__ == "__main__":
    unittest.main()
