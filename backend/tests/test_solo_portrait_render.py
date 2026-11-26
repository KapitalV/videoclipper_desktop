"""Regress real portrait-media Y-axis crops, including an FFmpeg encode."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from services import subtitle_service, video_renderer


def portrait_plan() -> dict:
    return {
        "layout": "solo",
        "source": {"w": 360, "h": 800},
        "crop": {"w": 360.0, "h": 640.0, "axis": "y"},
        "solo": {"series": [[0.0, 0.4], [0.5, 0.6]]},
        "output": {"width": 360, "height": 640},
    }


class SoloPortraitRenderTests(unittest.TestCase):
    def test_portrait_y_axis_filter_uses_source_height_for_pan_range(self) -> None:
        filters, size = video_renderer.build_filter_complex(portrait_plan(), "captions.ass")
        self.assertEqual(size, (360, 640))
        self.assertTrue(filters.startswith("crop=360:640:0:"))
        # An 800px-high source permits a 160px vertical pan. Using the 360px
        # width would incorrectly clamp every sample to zero.
        self.assertIn("min(160.0", filters)
        self.assertIn("(0.0+(160.0-0.0)", filters)
        self.assertIn("scale=360:640", filters)

    @unittest.skipUnless(
        (ROOT / "src-tauri/binaries/ffmpeg-x86_64-pc-windows-msvc.exe").is_file()
        and (ROOT / "src-tauri/binaries/ffprobe-x86_64-pc-windows-msvc.exe").is_file(),
        "Repository FFmpeg/FFprobe executables are required for the real encode regression.",
    )
    def test_portrait_y_axis_crop_encodes_and_decodes_real_video(self) -> None:
        ffmpeg = ROOT / "src-tauri/binaries/ffmpeg-x86_64-pc-windows-msvc.exe"
        ffprobe = ROOT / "src-tauri/binaries/ffprobe-x86_64-pc-windows-msvc.exe"
        (ROOT / "build").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="solo-portrait-render-", dir=ROOT / "build") as directory:
            work = Path(directory)
            source = work / "portrait.mp4"
            output = work / "rendered.mp4"
            subprocess.run(
                [str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                 "-i", "testsrc2=size=360x800:rate=30:duration=0.5", "-c:v", "libx264",
                 "-pix_fmt", "yuv420p", str(source)],
                capture_output=True, check=True, timeout=30,
                creationflags=video_renderer.CREATE_NO_WINDOW,
            )
            subtitles = subtitle_service.build_ass(
                [{"word": "Portrait", "start": 0.0, "end": 0.5}], work / "captions.ass",
                output_size=(360, 640),
            )
            actual = video_renderer.render_clip(
                str(source), output, portrait_plan(), subtitles, 0.0, 0.5, encoder="libx264",
            )
            self.assertEqual(actual, output)
            self.assertGreater(output.stat().st_size, 0)
            probe = subprocess.run(
                [str(ffprobe), "-v", "error", "-select_streams", "v:0", "-show_entries",
                 "stream=width,height", "-of", "json", str(output)],
                capture_output=True, check=True, timeout=30,
                creationflags=video_renderer.CREATE_NO_WINDOW,
            )
            self.assertEqual(json.loads(probe.stdout)["streams"][0], {"width": 360, "height": 640})
            subprocess.run(
                [str(ffmpeg), "-v", "error", "-xerror", "-i", str(output), "-f", "null", "-"],
                capture_output=True, check=True, timeout=30,
                creationflags=video_renderer.CREATE_NO_WINDOW,
            )


if __name__ == "__main__":
    unittest.main()
