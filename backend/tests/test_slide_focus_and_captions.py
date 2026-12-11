from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import app as engine_app
from database import Clip, Project
from services import subtitle_service, video_renderer

FFMPEG_EXE = ROOT / "src-tauri/binaries/ffmpeg-x86_64-pc-windows-msvc.exe"
FFPROBE_EXE = ROOT / "src-tauri/binaries/ffprobe-x86_64-pc-windows-msvc.exe"


def _write_file(path: Path, data: bytes = b"fixture-mp4") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class SlideFocusAndCaptionTests(unittest.TestCase):
    def test_css_hex_to_ass_conversion(self) -> None:
        self.assertEqual(subtitle_service.css_hex_to_ass("#FFFFFF"), "&H00FFFFFF")
        self.assertEqual(subtitle_service.css_hex_to_ass("#39FF14"), "&H0014FF39")
        self.assertEqual(subtitle_service.css_hex_to_ass("#FF2E54"), "&H00542EFF")
        self.assertEqual(subtitle_service.css_hex_to_ass("#000000", 0.5), "&H80000000")

    def test_build_ass_custom_trending_presets_position_and_font_staging(self) -> None:
        words = [
            {"word": "clutch", "start": 0.0, "end": 0.4},
            {"word": "play!", "start": 0.45, "end": 0.9},
        ]
        with tempfile.TemporaryDirectory() as folder:
            out_dir = Path(folder)

            # Hormozi Neon + dragged y_pct
            ass_hormozi = subtitle_service.build_ass(
                words,
                out_dir / "hormozi.ass",
                caption_config={
                    "enabled": True,
                    "preset": "hormozi",
                    "y_pct": 0.65,
                },
            )
            text = ass_hormozi.read_text(encoding="utf-8")
            self.assertIn("Style: Karaoke,Montserrat Black,82,", text)
            self.assertIn("&H0014FF39", text)  # Neon green BGR
            self.assertIn("\\an5\\pos(540,1248)", text)
            self.assertIn("CLUTCH", text)  # Uppercase forced by Hormozi preset
            self.assertTrue((out_dir / "fonts" / "Montserrat-Black.ttf").is_file())

            # Minimal Dark Pill (BorderStyle=3 opaque box)
            ass_pill = subtitle_service.build_ass(
                words,
                out_dir / "pill.ass",
                caption_config={"enabled": True, "preset": "minimal_pill", "position_preset": "seam"},
            )
            pill_text = ass_pill.read_text(encoding="utf-8")
            self.assertIn("Style: Karaoke,Inter,62,", pill_text)
            self.assertIn(",3,", pill_text)
            self.assertIn(",40,40,840,1", pill_text)
            self.assertTrue((out_dir / "fonts" / "Inter-Bold.ttf").is_file())

            # Disabled captions write empty events
            ass_disabled = subtitle_service.build_ass(
                words,
                out_dir / "disabled.ass",
                caption_config={"enabled": False},
            )
            self.assertNotIn("Dialogue:", ass_disabled.read_text(encoding="utf-8"))

    @unittest.skipUnless(
        FFMPEG_EXE.is_file() and FFPROBE_EXE.is_file(),
        "Repository FFmpeg/FFprobe binaries are required for real render smoke tests.",
    )
    def test_gaming_split_and_center_real_ffmpeg_smoke_renders(self) -> None:
        (ROOT / "build").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="slide-focus-smoke-", dir=ROOT / "build") as folder:
            work = Path(folder)
            source = work / "gaming_1080p.mp4"
            subprocess.run(
                [
                    str(FFMPEG_EXE), "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=30:duration=0.6",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=0.6",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    str(source),
                ],
                capture_output=True, check=True, timeout=30,
                creationflags=video_renderer.CREATE_NO_WINDOW,
            )

            # 1) Top Facecam + 16:9 zoomed-out Gameplay (contain_blur) + Hormozi font
            ass_top = subtitle_service.build_ass(
                [{"word": "INSANE", "start": 0.0, "end": 0.3}, {"word": "CLUTCH", "start": 0.3, "end": 0.6}],
                work / "top_dir" / "karaoke.ass",
                caption_config={"enabled": True, "preset": "gaming_neon", "position_preset": "seam"},
            )
            gaming_top_plan = {
                "layout": "gaming_split",
                "source": {"w": 1920, "h": 1080},
                "output": {"width": 1080, "height": 1920},
                "gaming": {
                    "facecam_position": "top",
                    "split_ratio": 0.45,
                    "facecam": {"x": 0.02, "y": 0.62, "w": 0.28, "h": 0.34, "fit": "cover"},
                    "gameplay": {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0, "fit": "contain_blur"},
                },
            }
            out_top = work / "out_gaming_top.mp4"
            video_renderer.render_clip(
                str(source), out_top, gaming_top_plan, ass_top, 0.0, 0.5, encoder="libx264",
            )
            self.assertGreater(out_top.stat().st_size, 0)
            probe_top = json.loads(
                subprocess.run(
                    [str(FFPROBE_EXE), "-v", "error", "-select_streams", "v:0",
                     "-show_entries", "stream=width,height", "-of", "json", str(out_top)],
                    capture_output=True, text=True, check=True, timeout=20,
                    creationflags=video_renderer.CREATE_NO_WINDOW,
                ).stdout
            )
            self.assertEqual(probe_top["streams"][0], {"width": 1080, "height": 1920})

            # 2) Bottom Facecam + contain_black
            ass_bot = subtitle_service.build_ass(
                [{"word": "WIN", "start": 0.0, "end": 0.5}],
                work / "bot_dir" / "karaoke.ass",
                caption_config={"enabled": True, "preset": "mrbeast", "y_pct": 0.55},
            )
            gaming_bot_plan = {
                "layout": "gaming_split",
                "source": {"w": 1920, "h": 1080},
                "output": {"width": 1080, "height": 1920},
                "gaming": {
                    "facecam_position": "bottom",
                    "split_ratio": 0.52,
                    "facecam": {"x": 0.70, "y": 0.62, "w": 0.28, "h": 0.34, "fit": "stretch"},
                    "gameplay": {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0, "fit": "contain_black"},
                },
            }
            out_bot = work / "out_gaming_bot.mp4"
            video_renderer.render_clip(
                str(source), out_bot, gaming_bot_plan, ass_bot, 0.0, 0.5, encoder="libx264",
            )
            self.assertGreater(out_bot.stat().st_size, 0)

            # 3) Static center crop
            static_plan = {
                "layout": "static_crop",
                "source": {"w": 1920, "h": 1080},
                "output": {"width": 1080, "height": 1920},
                "region": {"x": 0.2, "y": 0.1, "w": 0.6, "h": 0.8, "fit": "contain_blur"},
            }
            out_center = work / "out_center.mp4"
            video_renderer.render_clip(
                str(source), out_center, static_plan, ass_bot, 0.0, 0.5, encoder="libx264",
            )
            self.assertGreater(out_center.stat().st_size, 0)

            # 4) Fast frame preview extraction on local source
            preview = video_renderer.extract_preview_frame("file", str(source), at_seconds=0.2)
            self.assertTrue(preview["image_data_url"].startswith("data:image/jpeg;base64,"))
            self.assertEqual(preview["width"], 1920)
            self.assertEqual(preview["height"], 1080)

    def test_center_and_gaming_modes_skip_face_tracker_and_persist_edits(self) -> None:
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            root = Path(folder)
            source = _write_file(root / "game.mp4")
            project = Project(
                id="proj-gaming",
                source_type="file",
                source_value=str(source),
                output_format="9:16",
                output_width=1080,
                output_height=1920,
                transcript_json=json.dumps({
                    "language": "en",
                    "segments": [{"start": 0.0, "end": 22.0, "text": "Insane clutch moment"}],
                    "words": [
                        {"word": "Insane", "start": 0.0, "end": 0.5},
                        {"word": "clutch", "start": 0.5, "end": 1.0},
                        {"word": "moment", "start": 1.0, "end": 1.5},
                    ],
                }),
            )
            clips: dict[str, Clip] = {}
            captured_plans: list[dict] = []
            captured_caption_cfgs: list[dict] = []
            captured_words: list[list] = []

            def create_clip(**values):
                clip = Clip(id=f"clip-{len(clips) + 1}", **values)
                clips[clip.id] = clip
                return clip

            def update_clip(clip_id: str, **values):
                for key, value in values.items():
                    setattr(clips[clip_id], key, value)

            def fake_build_ass(words, path, **kwargs):
                captured_words.append(list(words))
                captured_caption_cfgs.append(dict(kwargs.get("caption_config") or {}))
                return _write_file(Path(path), b"[Script Info]")

            def fake_render(_src, output, plan, **_kwargs):
                captured_plans.append(plan)
                return _write_file(Path(output), b"mp4")

            stack.enter_context(patch.object(engine_app, "get_project", return_value=project))
            stack.enter_context(patch.object(engine_app, "create_clip", side_effect=create_clip))
            stack.enter_context(patch.object(engine_app, "update_clip", side_effect=update_clip))
            stack.enter_context(patch.object(engine_app, "get_clip", side_effect=lambda cid: clips.get(cid)))
            stack.enter_context(patch.object(engine_app, "update_project"))
            stack.enter_context(patch.object(engine_app.config, "resolve_clip_dir", side_effect=lambda _p, c: root / "work" / c))
            stack.enter_context(patch.object(engine_app.config, "output_dir", return_value=root / "output"))
            stack.enter_context(patch.object(engine_app.config, "get_setting", side_effect=lambda _k, d="": d))
            stack.enter_context(patch.object(engine_app.video_renderer, "probe_video", return_value={"duration": 30.0, "width": 1920, "height": 1080, "fps": 60.0}))
            stack.enter_context(patch.object(engine_app.transcription_service, "transcribe", return_value=json.loads(project.transcript_json)))
            stack.enter_context(patch.object(engine_app.highlight_service, "detect_highlights", return_value=[{
                "title": "Clutch Play", "start_time": 0.0, "end_time": 20.0, "hook_score": 91, "rationale": "Big clutch", "layout_type": "solo",
            }]))
            track_mock = stack.enter_context(patch.object(engine_app.face_tracker, "track_clip"))
            stack.enter_context(patch.object(engine_app.subtitle_service, "build_ass", side_effect=fake_build_ass))
            stack.enter_context(patch.object(engine_app.video_renderer, "render_clip", side_effect=fake_render))
            stack.enter_context(patch.object(engine_app.video_renderer, "extract_thumbnail", side_effect=lambda _s, p, **_k: _write_file(Path(p), b"webp")))

            req = engine_app.ProjectCreateRequest(
                source_type="file",
                source_value=str(source),
                crop_config=engine_app.CropConfig(mode="center"),
                caption_config=engine_app.CaptionConfig(preset="hormozi", highlight_color="#39FF14"),
            )
            engine_app.run_ingest_pipeline(engine_app.Job("job-center", "pipeline"), project.id, req)

            track_mock.assert_not_called()
            self.assertEqual(clips["clip-1"].layout_type, "center")
            self.assertEqual(captured_plans[0]["layout"], "solo")
            self.assertEqual(captured_plans[0]["solo"]["series"], [[0.0, 0.5], [20.0, 0.5]])
            self.assertEqual(captured_caption_cfgs[0]["highlight_color"], "#39FF14")

            # Re-render same clip with Gaming Split + edited custom caption words + inspect route
            stack.enter_context(patch.object(engine_app.config, "ENGINE_TOKEN", ""))
            stack.enter_context(patch.object(engine_app.config, "PACKAGED", False))
            stack.enter_context(patch.object(engine_app.licensing_service, "is_licensed", return_value=True))
            client = TestClient(engine_app.app)
            cap_res = client.get("/api/clips/clip-1/captions")
            self.assertEqual(cap_res.status_code, 200)
            self.assertEqual(len(cap_res.json()["words"]), 3)

            engine_app.run_render_only(
                engine_app.Job("job-rerender", "render"),
                "clip-1",
                {
                    "crop_config": engine_app.CropConfig(mode="gaming_top_facecam", split_ratio=0.42).model_dump(),
                    "caption_config": engine_app.CaptionConfig(preset="gaming_neon", highlight_color="#FF2E54", y_pct=0.42).model_dump(),
                    "custom_words": [
                        {"word": "FIXED", "start": 0.0, "end": 0.6, "probability": 1.0},
                        {"word": "CAPTION", "start": 0.6, "end": 1.2, "probability": 1.0},
                    ],
                },
            )
            track_mock.assert_not_called()
            self.assertEqual(clips["clip-1"].layout_type, "gaming_split")
            self.assertEqual(captured_plans[-1]["layout"], "gaming_split")
            self.assertEqual([w["word"] for w in captured_words[-1]], ["FIXED", "CAPTION"])
            self.assertIn("FIXED", clips["clip-1"].custom_words_json)


if __name__ == "__main__":
    unittest.main()
