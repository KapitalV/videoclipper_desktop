from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import yt_dlp

from services import video_renderer


class FakeYoutubeDL:
    last_options = None

    def __init__(self, options) -> None:
        self.options = options
        FakeYoutubeDL.last_options = options
        self.prepared_path = ""

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def extract_info(self, _url: str, download: bool = True):
        if download:
            template = self.options["outtmpl"]
            extension = "m4a" if "source-audio" in template else "mp4"
            self.prepared_path = template.replace("%(ext)s", extension)
            Path(self.prepared_path).write_bytes(b"media")
        return {
            "duration": 600.0,
            "width": 1920,
            "height": 1080,
            "fps": 30.0,
            "title": "Test source",
        }

    def prepare_filename(self, _info):
        return self.prepared_path


class FastVideoRendererTests(unittest.TestCase):
    def test_browser_cookies_are_passed_in_memory_without_export_file(self) -> None:
        def setting(key: str, default: str = "") -> str:
            return {
                "youtube_cookie_browser": "firefox",
                "youtube_cookie_profile": "signed-in-profile",
            }.get(key, default)

        with (
            patch.object(yt_dlp, "YoutubeDL", FakeYoutubeDL),
            patch.object(video_renderer.config, "get_setting", side_effect=setting),
        ):
            video_renderer.probe_url("https://example.test/video")

        options = FakeYoutubeDL.last_options
        self.assertEqual(
            options["cookiesfrombrowser"],
            ("firefox", "signed-in-profile", None, None),
        )
        self.assertNotIn("cookiefile", options)
        self.assertIs(options["logger"], video_renderer._YTDLP_LOGGER)

    def test_url_probe_does_not_download_media(self) -> None:
        with patch.object(yt_dlp, "YoutubeDL", FakeYoutubeDL):
            result = video_renderer.probe_url("https://example.test/video")

        self.assertEqual(result["duration"], 600.0)
        self.assertEqual(result["width"], 1920)
        self.assertTrue(FakeYoutubeDL.last_options["skip_download"])

    def test_audio_only_ingest_uses_low_bitrate_audio_format(self) -> None:
        with (
            tempfile.TemporaryDirectory(dir="D:\\CodexTemp\\electroshorts") as folder,
            patch.object(yt_dlp, "YoutubeDL", FakeYoutubeDL),
            patch.object(video_renderer.ffmpeg_locator, "ffmpeg", return_value="ffmpeg.exe"),
        ):
            path = video_renderer.download_audio_for_transcription(
                "https://example.test/video", Path(folder)
            )

        self.assertIn("ba[abr<=128]", FakeYoutubeDL.last_options["format"])
        self.assertTrue(path.endswith("source-audio.m4a"))

    def test_section_download_applies_padding_and_720p_cap(self) -> None:
        with (
            tempfile.TemporaryDirectory(dir="D:\\CodexTemp\\electroshorts") as folder,
            patch.object(yt_dlp, "YoutubeDL", FakeYoutubeDL),
        ):
            path, padded_start, padded_end = video_renderer.download_clip_section(
                "https://example.test/video",
                2.0,
                10.0,
                Path(folder) / "clip.mp4",
                "D:\\ffmpeg.exe",
            )
            options = FakeYoutubeDL.last_options
            ranges = list(options["download_ranges"]({"duration": 600.0}, None))

        self.assertEqual((padded_start, padded_end), (0.0, 13.0))
        self.assertEqual(ranges, [{"start_time": 0.0, "end_time": 13.0}])
        self.assertIn("height<=720", options["format"])
        self.assertEqual(options["ffmpeg_location"], "D:\\ffmpeg.exe")
        self.assertFalse(options["force_keyframes_at_cuts"])
        self.assertTrue(path.endswith("clip.mp4"))

    def test_auto_encoder_prefers_qsv_and_has_cpu_fallback(self) -> None:
        video_renderer._encoder_cache.clear()
        with patch.object(video_renderer, "_encoder_supported", return_value=True) as supported:
            self.assertEqual(video_renderer.resolve_encoder("auto"), "h264_qsv")
        supported.assert_called_once_with("h264_qsv")

        video_renderer._encoder_cache.clear()
        with patch.object(video_renderer, "_encoder_supported", return_value=False):
            self.assertEqual(video_renderer.resolve_encoder("h264_qsv"), "libx264")

    def test_fast_encoder_and_scaler_settings(self) -> None:
        self.assertEqual(
            video_renderer.encoder_args("h264_qsv"),
            ["-c:v", "h264_qsv", "-preset", "veryfast", "-global_quality", "25"],
        )
        plan = {
            "layout": "solo",
            "source": {"w": 1920, "h": 1080},
            "crop": {"w": 607.5, "h": 1080.0, "axis": "x"},
            "solo": {"series": [[0.0, 0.5]]},
        }
        filtergraph, _size = video_renderer.build_filter_complex(plan, "captions.ass")
        self.assertIn("flags=bilinear", filtergraph)


if __name__ == "__main__":
    unittest.main()
