from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from pydantic import ValidationError

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import app as engine_app
from services import subtitle_service, video_renderer


class OutputFormatTests(unittest.TestCase):
    def test_project_request_only_accepts_supported_formats(self) -> None:
        request = engine_app.ProjectCreateRequest(source_value="video.mp4", output_format="1:1")
        self.assertEqual(request.output_format, "1:1")
        with self.assertRaises(ValidationError):
            engine_app.ProjectCreateRequest(source_value="video.mp4", output_format="4:5")

    def test_tracking_plan_is_retargeted_to_wide_canvas(self) -> None:
        plan = {
            "layout": "solo",
            "source": {"w": 1920, "h": 1080},
            "crop": {"w": 607.5, "h": 1080, "axis": "x"},
            "solo": {"series": [[0.0, 0.4], [10.0, 0.6]]},
        }
        result = engine_app._retarget_crop_plan(plan, 16 / 9, (1920, 1080))
        self.assertEqual(result["crop"], {"w": 1920.0, "h": 1080.0, "axis": "y"})
        self.assertEqual(result["output"], {"width": 1920, "height": 1080})

    def test_split_tracking_plan_can_be_rendered_as_solo(self) -> None:
        plan = {
            "layout": "split",
            "source": {"w": 1920, "h": 1080},
            "crop": {"w": 1215.0, "h": 1080.0, "axis": "x"},
            "split": {
                "a": [[0.0, 0.3], [10.0, 0.4]],
                "b": [[0.0, 0.7], [10.0, 0.6]],
            },
        }

        selected = engine_app._select_crop_plan_layout(plan, "solo")
        result = engine_app._retarget_crop_plan(selected, 9 / 16, (1080, 1920))

        self.assertEqual(result["layout"], "solo")
        self.assertEqual(result["solo"]["series"], [[0.0, 0.3], [10.0, 0.4]])
        filters, size = video_renderer.build_filter_complex(result, "karaoke.ass")
        self.assertEqual(size, (1080, 1920))
        self.assertIn("scale=1080:1920", filters)

    def test_renderer_rejects_mismatched_layout_with_render_error(self) -> None:
        plan = {
            "layout": "solo",
            "source": {"w": 1920, "h": 1080},
            "crop": {"w": 607.5, "h": 1080.0, "axis": "x"},
            "split": {"a": [[0.0, 0.3]], "b": [[0.0, 0.7]]},
        }
        with self.assertRaisesRegex(video_renderer.RenderError, "Invalid solo crop plan"):
            video_renderer.build_filter_complex(plan, "karaoke.ass")

    def test_renderer_and_subtitles_use_selected_canvas(self) -> None:
        plan = {
            "layout": "solo",
            "source": {"w": 1920, "h": 1080},
            "crop": {"w": 1080, "h": 1080, "axis": "x"},
            "solo": {"series": [[0.0, 0.5]]},
            "output": {"width": 1080, "height": 1080},
        }
        filters, size = video_renderer.build_filter_complex(plan, "karaoke.ass")
        self.assertEqual(size, (1080, 1080))
        self.assertIn("scale=1080:1080", filters)

        with tempfile.TemporaryDirectory() as folder:
            output = subtitle_service.build_ass(
                [{"word": "hello", "start": 0.0, "end": 0.5}],
                Path(folder) / "square.ass",
                output_size=(1080, 1080),
            )
            text = output.read_text(encoding="utf-8")
        self.assertIn("PlayResX: 1080", text)
        self.assertIn("PlayResY: 1080", text)


if __name__ == "__main__":
    unittest.main()
