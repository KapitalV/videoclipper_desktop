from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import app as engine_app
import config
from database import Clip, Project
from services import assemblyai_service, face_tracker, groq_whisper_service, highlight_service, subtitle_service, transcription_service, video_renderer


class ParallelAndFreeCloudTests(unittest.TestCase):
    def test_parallel_render_pipeline_runs_clips_concurrently(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "source.mp4"
            source.write_bytes(b"video")
            project = Project(
                id="proj-par",
                source_type="file",
                source_value=str(source),
                processing_mode="offline" if hasattr(Project, "processing_mode") else "9:16",
            )
            clips: dict[str, Clip] = {}
            counter_lock = threading.Lock()
            active = 0
            peak_active = 0

            def create_clip(**values):
                clip = Clip(id=f"clip-{len(clips) + 1}", **values)
                clips[clip.id] = clip
                return clip

            def update_clip(clip_id: str, **values):
                for key, value in values.items():
                    setattr(clips[clip_id], key, value)

            def concurrent_render(_src, output, _plan, **_kwargs):
                nonlocal active, peak_active
                with counter_lock:
                    active += 1
                    peak_active = max(peak_active, active)
                try:
                    # Wait briefly so sibling worker enters render_clip concurrently.
                    threading.Event().wait(0.08)
                    Path(output).parent.mkdir(parents=True, exist_ok=True)
                    Path(output).write_bytes(b"mp4")
                finally:
                    with counter_lock:
                        active -= 1

            proposals = [
                {
                    "title": f"Clip {i}",
                    "start_time": i * 25.0,
                    "end_time": i * 25.0 + 20.0,
                    "hook_score": 90 - i,
                    "rationale": "Hook",
                    "layout_type": "solo",
                }
                for i in range(3)
            ]
            transcript = {
                "language": "en",
                "segments": [{"start": 0.0, "end": 80.0, "text": "hello world"}],
                "words": [{"word": "hello", "start": 1.0, "end": 1.5}],
            }
            job = engine_app.Job("job-par", "pipeline")
            options = engine_app.ProjectCreateRequest(
                source_type="file",
                source_value=str(source),
                processing_mode="offline",
                priority_clip_count=2,
            )

            with ExitStack() as stack:
                stack.enter_context(patch.object(engine_app, "get_project", return_value=project))
                stack.enter_context(patch.object(engine_app, "create_clip", side_effect=create_clip))
                stack.enter_context(patch.object(engine_app, "update_clip", side_effect=update_clip))
                stack.enter_context(patch.object(engine_app, "get_clip", side_effect=clips.get))
                stack.enter_context(patch.object(engine_app, "update_project"))
                stack.enter_context(patch.object(engine_app.config, "resolve_clip_dir", side_effect=lambda _p, c: root / c))
                stack.enter_context(patch.object(engine_app.config, "output_dir", return_value=root / "out"))
                stack.enter_context(patch.object(engine_app.config, "get_setting", side_effect=lambda _k, d="": d))
                stack.enter_context(patch.object(engine_app.video_renderer, "probe_video", return_value={"duration": 90.0, "width": 1280, "height": 720, "fps": 30.0}))
                stack.enter_context(patch.object(engine_app.video_renderer, "resolve_encoder", return_value="h264_qsv"))
                stack.enter_context(patch.object(engine_app.video_renderer, "render_clip", side_effect=concurrent_render))
                stack.enter_context(patch.object(engine_app.video_renderer, "extract_thumbnail", side_effect=lambda _s, p, **_k: Path(p)))
                stack.enter_context(patch.object(engine_app.transcription_service, "transcribe", return_value=transcript))
                stack.enter_context(patch.object(engine_app.highlight_service, "detect_highlights", return_value=proposals))
                stack.enter_context(patch.object(engine_app.face_tracker, "track_clip", return_value={"layout": "solo", "source": {"w": 1280, "h": 720}, "crop": {"w": 405, "h": 720, "axis": "x"}, "solo": {"series": [[0.0, 0.5]]}}))
                stack.enter_context(patch.object(engine_app.subtitle_service, "clip_words", return_value=[]))
                stack.enter_context(patch.object(engine_app.subtitle_service, "write_empty_ass", side_effect=lambda p, **_k: Path(p)))
                result = engine_app.run_ingest_pipeline(job, project.id, options)

        self.assertGreaterEqual(peak_active, 2)
        self.assertEqual(result["ready_clips"], 3)
        self.assertEqual(result["total_clips"], 3)

    def test_gemini_cloud_transcription_used_when_groq_absent_or_rate_limited(self) -> None:
        gemini_payload = {
            "language": "en",
            "duration": 10.0,
            "model": "gemini-3.5-flash-lite",
            "device": "gemini-cloud",
            "words": [{"word": "hi", "start": 0.0, "end": 0.5}],
            "segments": [{"start": 0.0, "end": 1.0, "text": "hi"}],
            "text": "hi",
        }
        with (
            patch.object(
                transcription_service.config,
                "get_setting",
                side_effect=lambda k, d="": "AIza-free" if k == "gemini_api_key" else d,
            ),
            patch.object(transcription_service, "_transcribe_gemini_fast", return_value=gemini_payload) as gem_call,
            patch.object(transcription_service, "_transcribe_local") as local_call,
        ):
            res = transcription_service.transcribe("source.mp4", processing_mode="fast_cloud")

        gem_call.assert_called_once()
        local_call.assert_not_called()
        self.assertEqual(res["device"], "gemini-cloud")

        with (
            patch.object(
                transcription_service.config,
                "get_setting",
                side_effect=lambda k, d="": {"gemini_api_key": "AIza", "groq_api_key": "gsk"}.get(k, d),
            ),
            patch.object(groq_whisper_service, "transcribe", side_effect=groq_whisper_service.GroqRateLimitError("429")),
            patch.object(transcription_service, "_transcribe_gemini_fast", return_value=gemini_payload) as gem_call_2,
            patch.object(transcription_service, "_transcribe_local") as local_call_2,
        ):
            res2 = transcription_service.transcribe("source.mp4", processing_mode="fast_cloud")

        gem_call_2.assert_called_once()
        local_call_2.assert_not_called()
        self.assertEqual(res2["device"], "gemini-cloud")

    def test_highlight_groq_fallback_and_sparse_heuristic_resilience(self) -> None:
        sparse_transcript = {
            "segments": [
                {"start": 10.0, "end": 13.0, "text": "Short trailer line."},
                {"start": 340.0, "end": 345.0, "text": "End title."},
            ]
        }
        groq_json = json.dumps(
            {
                "clips": [
                    {
                        "title": "Trailer Peak",
                        "start_time": 10.0,
                        "end_time": 30.0,
                        "hook_score": 88,
                        "rationale": "Strong hook",
                        "layout_type": "solo",
                    }
                ]
            }
        )
        with (
            patch.object(highlight_service.config, "has_setting", return_value=True),
            patch.object(
                highlight_service.config,
                "get_setting",
                side_effect=lambda k, d="": "gsk-key" if k == "groq_api_key" else d,
            ),
            patch.object(highlight_service, "_call_gemini", side_effect=highlight_service.HighlightError("503")),
            patch.object(highlight_service, "_call_groq", return_value=groq_json) as groq_call,
        ):
            clips = highlight_service.detect_highlights(sparse_transcript, processing_mode="fast_cloud")

        groq_call.assert_called_once()
        self.assertEqual(clips[0]["detection_provider"], "Groq AI (Cloud)")

        # If all AI providers fail on sparse media, heuristic still returns balanced slices.
        with (
            patch.object(highlight_service.config, "has_setting", return_value=False),
            patch.object(highlight_service.config, "get_setting", side_effect=lambda _k, d="": d),
            patch.object(highlight_service, "_call_ollama", side_effect=highlight_service.HighlightError("refused")),
        ):
            fallback_clips = highlight_service.detect_highlights(sparse_transcript, processing_mode="offline")

        self.assertGreaterEqual(len(fallback_clips), 1)
        self.assertEqual(fallback_clips[0]["detection_provider"], "Local Heuristic")

    def test_ytdlp_info_cache_reuses_extracted_metadata(self) -> None:
        video_renderer._info_cache.clear()

        class CachingYDL:
            extract_calls = 0
            process_calls = 0

            def extract_info(self, _url, download=False):
                CachingYDL.extract_calls += 1
                return {"id": "vid1", "duration": 120.0}

            def process_ie_result(self, info, download=False):
                CachingYDL.process_calls += 1
                return info

        ydl = CachingYDL()
        with patch.object(video_renderer.config, "get_setting", side_effect=lambda _k, d="": d):
            video_renderer._extract_info_cached(ydl, "https://youtube.com/watch?v=vid1", download=False)
            video_renderer._extract_info_cached(ydl, "https://youtube.com/watch?v=vid1", download=True)

        self.assertEqual(CachingYDL.extract_calls, 1)
        self.assertEqual(CachingYDL.process_calls, 1)

    def test_face_tracker_uses_distinct_detector_per_thread_and_cleans_up(self) -> None:
        created = []

        class FakeFD:
            def __init__(self, **_kwargs):
                self.closed = False
                created.append(self)

            def close(self):
                self.closed = True

        fake_mp = type(
            "FakeMP",
            (),
            {"solutions": type("Sol", (), {"face_detection": type("FDMod", (), {"FaceDetection": FakeFD})})},
        )
        face_tracker.cleanup_detector()
        with patch.dict(sys.modules, {"mediapipe": fake_mp}):
            t1_det = []
            t2_det = []
            th1 = threading.Thread(target=lambda: t1_det.append(face_tracker._get_mediapipe()))
            th2 = threading.Thread(target=lambda: t2_det.append(face_tracker._get_mediapipe()))
            th1.start()
            th2.start()
            th1.join()
            th2.join()

        self.assertEqual(len(created), 2)
        self.assertIsNot(t1_det[0], t2_det[0])
        face_tracker.cleanup_detector()
        self.assertTrue(all(item.closed for item in created))

    def test_assemblyai_service_normalizes_ms_words_and_platform_label(self) -> None:
        normalized = assemblyai_service.normalize_assemblyai_response(
            {
                "language_code": "hi",
                "audio_duration": 4.2,
                "text": "Namaste duniya. Kaise ho?",
                "words": [
                    {"text": "Namaste", "start": 100, "end": 500, "confidence": 0.98},
                    {"text": "duniya.", "start": 550, "end": 1200, "confidence": 0.97},
                    {"text": "Kaise", "start": 2200, "end": 2700, "confidence": 0.99},
                    {"text": "ho?", "start": 2750, "end": 3200, "confidence": 0.95},
                ],
            }
        )
        self.assertEqual(normalized["provider"], "Assembly AI")
        self.assertEqual(normalized["language"], "hi")
        self.assertEqual(normalized["words"][0], {"word": "Namaste", "start": 0.1, "end": 0.5, "probability": 0.98})
        self.assertEqual(len(normalized["segments"]), 2)
        self.assertEqual(normalized["segments"][0]["text"], "Namaste duniya.")

    def test_startup_api_key_snapshot_requires_restart_to_apply_edits(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with (
                patch.object(config, "ELECTRO_HOME", root),
                patch.object(config, "SETTINGS_VAULT_PATH", root / ".settings_vault"),
                patch.object(config, "_vault_cache", None),
                patch.object(config, "_startup_api_keys", None),
            ):
                config.set_settings_bulk({"groq_api_key": "gsk_old", "assemblyai_api_key": "aai_old"})
                config.snapshot_startup_api_keys()
                self.assertEqual(config.get_setting("groq_api_key"), "gsk_old")
                self.assertFalse(config.restart_required_for_api_keys())

                # Edit & remove keys on disk -> running boot snapshot stays pinned until restart
                config.set_settings_bulk({"groq_api_key": "gsk_new", "assemblyai_api_key": ""})
                self.assertEqual(config.get_setting("groq_api_key"), "gsk_old")
                self.assertEqual(config.get_setting("assemblyai_api_key"), "aai_old")
                snap = config.runtime_snapshot()
                self.assertTrue(snap["restart_required"])
                self.assertTrue(snap["has_groq_key"])
                self.assertFalse(snap["has_assemblyai_key"])

                # Simulated restart reloads new persisted vault values
                config.snapshot_startup_api_keys()
                self.assertEqual(config.get_setting("groq_api_key"), "gsk_new")
                self.assertEqual(config.get_setting("assemblyai_api_key"), "")
                self.assertFalse(config.restart_required_for_api_keys())

    def test_pipeline_emits_transcription_provider_without_api_suffix(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "source.mp4"
            source.write_bytes(b"video")
            project = Project(id="proj-tprov", source_type="file", source_value=str(source))
            clips: dict[str, Clip] = {}

            def create_clip(**values):
                c = Clip(id=f"c-{len(clips) + 1}", **values)
                clips[c.id] = c
                return c

            def update_clip(clip_id: str, **values):
                for k, v in values.items():
                    setattr(clips[clip_id], k, v)

            transcript = {
                "language": "en",
                "provider": "Assembly AI",
                "segments": [{"start": 0.0, "end": 20.0, "text": "hello world"}],
                "words": [{"word": "hello", "start": 0.0, "end": 0.5}],
            }
            job = engine_app.Job("job-tprov", "pipeline")
            options = engine_app.ProjectCreateRequest(source_type="file", source_value=str(source), processing_mode="fast_cloud")

            with ExitStack() as stack:
                stack.enter_context(patch.object(engine_app, "get_project", return_value=project))
                stack.enter_context(patch.object(engine_app, "create_clip", side_effect=create_clip))
                stack.enter_context(patch.object(engine_app, "update_clip", side_effect=update_clip))
                stack.enter_context(patch.object(engine_app, "get_clip", side_effect=clips.get))
                stack.enter_context(patch.object(engine_app, "update_project"))
                stack.enter_context(patch.object(engine_app.config, "resolve_clip_dir", side_effect=lambda _p, c: root / c))
                stack.enter_context(patch.object(engine_app.config, "output_dir", return_value=root / "out"))
                stack.enter_context(patch.object(engine_app.config, "get_setting", side_effect=lambda _k, d="": d))
                stack.enter_context(patch.object(engine_app.video_renderer, "probe_video", return_value={"duration": 30.0, "width": 1280, "height": 720, "fps": 30.0}))
                stack.enter_context(patch.object(engine_app.video_renderer, "render_clip", side_effect=lambda _s, out, *_a, **_k: (Path(out).parent.mkdir(parents=True, exist_ok=True), Path(out).write_bytes(b"mp4"))))
                stack.enter_context(patch.object(engine_app.video_renderer, "extract_thumbnail", side_effect=lambda _s, p, **_k: Path(p)))
                stack.enter_context(patch.object(engine_app.transcription_service, "transcribe", return_value=transcript))
                stack.enter_context(patch.object(engine_app.highlight_service, "detect_highlights", return_value=[{"title": "One", "start_time": 0.0, "end_time": 16.0, "hook_score": 90, "rationale": "r", "layout_type": "solo", "detection_provider": "Gemini AI (Cloud)"}]))
                stack.enter_context(patch.object(engine_app.face_tracker, "track_clip", return_value={"layout": "solo", "source": {"w": 1280, "h": 720}, "crop": {"w": 405, "h": 720, "axis": "x"}, "solo": {"series": [[0.0, 0.5]]}}))
                stack.enter_context(patch.object(engine_app.subtitle_service, "clip_words", return_value=[]))
                stack.enter_context(patch.object(engine_app.subtitle_service, "write_empty_ass", side_effect=lambda p, **_k: Path(p)))
                engine_app.run_ingest_pipeline(job, project.id, options)

        transcribe_done = next(e for e in job.events if e.get("stage") == "transcribe" and e.get("status") == "done")
        self.assertEqual(transcribe_done["transcription_provider"], "Assembly AI")
        self.assertEqual(transcribe_done["message"], "Transcription through Assembly AI · 1 words, language=en")
        self.assertNotIn("API", transcribe_done["message"])

    def test_ytdlp_info_cache_ignores_unpicklable_thread_lock_objects(self) -> None:
        video_renderer._info_cache.clear()

        class UnpicklableObj:
            def __init__(self) -> None:
                self.lock = threading.Lock()

        class LockedYDL:
            process_calls = 0

            def extract_info(self, _url, download=False):
                return {
                    "id": "vid_lock",
                    "duration": 120.0,
                    "formats": [{"format_id": "18", "url": "https://cdn.example/v.mp4"}],
                    "requested_formats": [{"format_id": "18"}],
                    "requested_downloads": [{"filepath": "source.mp4", "__postprocessors": [UnpicklableObj()]}],
                    "cookiejar": UnpicklableObj(),
                }

            def process_ie_result(self, info, download=False):
                LockedYDL.process_calls += 1
                self.assert_safe = info
                return info

        ydl = LockedYDL()
        with patch.object(video_renderer.config, "get_setting", side_effect=lambda _k, d="": d):
            first = video_renderer._extract_info_cached(ydl, "https://youtube.com/watch?v=vid_lock", download=True)
            second = video_renderer._extract_info_cached(ydl, "https://youtube.com/watch?v=vid_lock", download=True)

        self.assertEqual(first["id"], "vid_lock")
        self.assertEqual(LockedYDL.process_calls, 1)
        self.assertNotIn("requested_downloads", second)
        self.assertNotIn("requested_formats", second)
        self.assertNotIn("cookiejar", second)
        video_renderer._info_cache.clear()

    def test_render_clip_auto_falls_back_to_libx264_on_hw_encoder_failure(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ass_path = root / "karaoke.ass"
            ass_path.write_text("[Script Info]\n", encoding="utf-8")
            out_path = root / "out.mp4"
            plan = {
                "layout": "solo",
                "source": {"w": 1280, "h": 720},
                "crop": {"w": 405, "h": 720, "axis": "x"},
                "solo": {"series": [[0.0, 0.5]]},
                "output": {"width": 1080, "height": 1920},
            }
            encoders_tried = []

            def fake_run(_src, out, _fc, enc, *_args, **_kwargs):
                encoders_tried.append(enc)
                if enc == "h264_qsv":
                    raise video_renderer.RenderError("QSV busy")
                out.write_bytes(b"mp4")
                return out

            with (
                patch.object(video_renderer.config, "get_setting", side_effect=lambda _k, d="": d),
                patch.object(video_renderer, "resolve_encoder", return_value="h264_qsv"),
                patch.object(video_renderer, "_run_ffmpeg_render", side_effect=fake_run),
            ):
                result = video_renderer.render_clip("src.mp4", out_path, plan, ass_path, 0.0, 20.0)

        self.assertEqual(encoders_tried, ["h264_qsv", "libx264"])
        self.assertEqual(result, out_path)

    def test_clip_words_keeps_monotonic_bounds_near_clip_end(self) -> None:
        words = [
            {"word": "ok", "start": 10.0, "end": 10.4},
            {"word": "edge", "start": 29.99, "end": 30.3},
        ]
        rebased = subtitle_service.clip_words(words, 10.0, 30.0)
        self.assertEqual(len(rebased), 2)
        for item in rebased:
            self.assertGreaterEqual(item["start"], 0.0)
            self.assertLess(item["start"], item["end"])
            self.assertLessEqual(item["end"], 20.0)

    def test_run_render_only_falls_back_to_download_url_when_section_fails(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source_file = root / "proj" / "source.mp4"
            source_file.parent.mkdir(parents=True, exist_ok=True)
            project = Project(
                id="proj-retry",
                source_type="url",
                source_value="https://youtu.be/retry123",
                transcript_json=json.dumps({"words": [{"word": "hi", "start": 10.0, "end": 10.5}]}),
            )
            clip = Clip(
                id="clip-retry",
                project_id="proj-retry",
                title="Retry clip",
                start_time=10.0,
                end_time=35.0,
                layout_type="solo",
                output_format="9:16",
            )
            job = engine_app.Job("job-retry", "render")

            def fake_download_url(_url, dest_dir, **_kwargs):
                Path(dest_dir).mkdir(parents=True, exist_ok=True)
                p = Path(dest_dir) / "source.mp4"
                p.write_bytes(b"mp4")
                return str(p)

            with ExitStack() as stack:
                stack.enter_context(patch.object(engine_app, "get_clip", return_value=clip))
                stack.enter_context(patch.object(engine_app, "get_project", return_value=project))
                stack.enter_context(patch.object(engine_app, "update_clip"))
                stack.enter_context(patch.object(engine_app, "refresh_project_clip_status"))
                stack.enter_context(patch.object(engine_app.config, "resolve_project_dir", return_value=root / "proj"))
                stack.enter_context(patch.object(engine_app.config, "resolve_clip_dir", return_value=root / "clip"))
                stack.enter_context(patch.object(engine_app.config, "output_dir", return_value=root / "out"))
                stack.enter_context(patch.object(engine_app.config, "get_setting", side_effect=lambda _k, d="": d))
                stack.enter_context(patch.object(engine_app.ffmpeg_locator, "ffmpeg", return_value="ffmpeg.exe"))
                stack.enter_context(patch.object(engine_app.video_renderer, "download_clip_section", side_effect=video_renderer.RenderError("WinError 50")))
                stack.enter_context(patch.object(engine_app.video_renderer, "download_url", side_effect=fake_download_url))
                stack.enter_context(patch.object(engine_app.face_tracker, "track_clip", return_value={"layout": "solo", "source": {"w": 1280, "h": 720}, "crop": {"w": 405, "h": 720, "axis": "x"}, "solo": {"series": [[0.0, 0.5]]}}))
                stack.enter_context(patch.object(engine_app.video_renderer, "render_clip", side_effect=lambda _s, out, *_a, **_k: (Path(out).parent.mkdir(parents=True, exist_ok=True), Path(out).write_bytes(b"mp4"), out)[2]))
                stack.enter_context(patch.object(engine_app.video_renderer, "extract_thumbnail", side_effect=lambda _s, p, **_k: Path(p)))
                result = engine_app.run_render_only(job, clip.id, {})

        self.assertEqual(result["clip_id"], "clip-retry")


if __name__ == "__main__":
    unittest.main()
