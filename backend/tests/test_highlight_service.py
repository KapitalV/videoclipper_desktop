from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from services import highlight_service


TRANSCRIPT = {
    "segments": [
        {
            "start": 0.0,
            "end": 30.0,
            "text": "The biggest mistake is waiting. Start now and discover why it works.",
        }
    ]
}


def model_response() -> str:
    return json.dumps(
        {
            "clips": [
                {
                    "title": "Start Before You Are Ready",
                    "start_time": 0,
                    "end_time": 30,
                    "hook_score": 92,
                    "rationale": "A direct challenge creates immediate curiosity.",
                    "layout_type": "solo",
                }
            ]
        }
    )


class HighlightProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        # Never load user settings or contact a provider during regression tests.
        settings = patch.object(highlight_service.config, "get_setting", side_effect=lambda _key, default="": default)
        settings.start()
        self.addCleanup(settings.stop)

    def test_offline_mode_skips_gemini_even_with_saved_key(self) -> None:
        for explicit_mode in (None, "offline"):
            with (
                self.subTest(mode=explicit_mode),
                patch.object(highlight_service.config, "has_setting", return_value=True),
                patch.object(highlight_service, "_call_gemini") as gemini,
                patch.object(highlight_service, "_call_ollama", return_value=model_response()),
            ):
                clips = highlight_service.detect_highlights(TRANSCRIPT, processing_mode=explicit_mode)
                gemini.assert_not_called()
                self.assertEqual(clips[0]["detection_provider"], "Ollama (Local LLM)")

    def test_offline_mode_skips_remote_ollama(self) -> None:
        with (
            patch.object(highlight_service.config, "get_setting", side_effect=lambda key, default="": "https://remote.example/v1" if key == "ollama_base_url" else default),
            patch.object(highlight_service, "_call_gemini") as gemini,
            patch.object(highlight_service, "_call_ollama") as ollama,
        ):
            clips = highlight_service.detect_highlights(TRANSCRIPT, processing_mode="offline")
        gemini.assert_not_called()
        ollama.assert_not_called()
        self.assertEqual(clips[0]["detection_provider"], "Local Heuristic")

    def test_bad_provider_payloads_fall_back_to_ollama(self) -> None:
        valid = json.loads(model_response())["clips"][0]
        payloads = [None, [], "prefix {broken json}", '{"clips":[]}', '{"clips":[null, 2, "bad"]}']
        for key, value in (("hook_score", "high"), ("hook_score", None), ("hook_score", float("inf")), ("start_time", float("nan")), ("end_time", True), ("start_time", 999)):
            payloads.append(json.dumps({"clips": [{**valid, key: value}]}))
        for raw in payloads:
            with (
                self.subTest(raw=raw),
                patch.object(highlight_service.config, "has_setting", return_value=True),
                patch.object(highlight_service, "_call_gemini", return_value=raw),
                patch.object(highlight_service, "_call_ollama", return_value=model_response()) as fallback,
                self.assertLogs(highlight_service.logger, level="WARNING"),
            ):
                clips = highlight_service.detect_highlights(TRANSCRIPT, processing_mode="fast_cloud")
                fallback.assert_called_once()
                self.assertEqual(clips[0]["detection_provider"], "Ollama (Local LLM)")

    def test_mixed_proposals_preserve_valid_zero_score_and_clip_bounds(self) -> None:
        valid = json.loads(model_response())["clips"][0]
        raw = json.dumps({"clips": [None, {**valid, "hook_score": "high"}, {**valid, "start_time": -3, "end_time": 999, "hook_score": 0}]})
        with (
            patch.object(highlight_service.config, "has_setting", return_value=True),
            patch.object(highlight_service, "_call_gemini", return_value=raw),
            patch.object(highlight_service, "_call_ollama") as fallback,
        ):
            clips = highlight_service.detect_highlights(TRANSCRIPT, processing_mode="fast_cloud")
        self.assertEqual(len(clips), 1)
        self.assertEqual((clips[0]["start_time"], clips[0]["end_time"], clips[0]["hook_score"]), (0, 30, 0))
        fallback.assert_not_called()

    def test_non_json_http_responses_are_normalized(self) -> None:
        response = Mock(status_code=200)
        response.json.side_effect = ValueError("not JSON")
        with (
            patch.object(highlight_service.config, "get_setting", return_value="test-value"),
            patch.object(highlight_service.httpx, "post", return_value=response),
        ):
            for provider in (highlight_service._call_gemini, highlight_service._call_ollama):
                with self.subTest(provider=provider.__name__), self.assertRaises(highlight_service.HighlightError):
                    provider("prompt")

    def test_gemini_uses_supported_model_and_header_authentication(self) -> None:
        response = Mock(status_code=200)
        response.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": model_response()}]}}]
        }
        with (
            patch.object(highlight_service.config, "get_setting", return_value="secret-key"),
            patch.object(highlight_service.httpx, "post", return_value=response) as post,
        ):
            raw = highlight_service._call_gemini("prompt")

        self.assertEqual(raw, model_response())
        self.assertIn("gemini-3.6-flash:generateContent", post.call_args.args[0])
        self.assertEqual(post.call_args.kwargs["headers"]["x-goog-api-key"], "secret-key")
        self.assertNotIn("params", post.call_args.kwargs)

    def test_successful_gemini_result_records_cloud_provider(self) -> None:
        with (
            patch.object(highlight_service.config, "has_setting", return_value=True),
            patch.object(highlight_service, "_call_gemini", return_value=model_response()),
            patch.object(highlight_service, "_call_ollama") as ollama,
        ):
            clips = highlight_service.detect_highlights(TRANSCRIPT, target_count=3, processing_mode="fast_cloud")

        self.assertEqual(clips[0]["detection_provider"], "Gemini AI (Cloud)")
        ollama.assert_not_called()

    def test_failed_ai_providers_warn_and_record_heuristic_provider(self) -> None:
        with (
            patch.object(highlight_service.config, "has_setting", return_value=True),
            patch.object(
                highlight_service,
                "_call_gemini",
                side_effect=highlight_service.HighlightError("HTTP 429"),
            ),
            patch.object(
                highlight_service,
                "_call_ollama",
                side_effect=highlight_service.HighlightError("connection refused on 11434"),
            ),
            self.assertLogs(highlight_service.logger, level="WARNING") as logs,
        ):
            clips = highlight_service.detect_highlights(TRANSCRIPT, target_count=3, processing_mode="fast_cloud")

        self.assertEqual(clips[0]["detection_provider"], "Local Heuristic")
        combined = " ".join(logs.output)
        self.assertIn("HTTP 429", combined)
        self.assertIn("connection refused on 11434", combined)


    def test_clip_durations_enforce_20_to_50s_with_scene_snapping(self) -> None:
        segments = [
            {"start": 0.0, "end": 8.0, "text": "Intro hook line."},
            {"start": 8.2, "end": 22.0, "text": "Here is the secret truth behind this."},
            {"start": 22.3, "end": 37.0, "text": "And why it changes results."},
            {"start": 40.0, "end": 55.0, "text": "Second scene begins now."},
            {"start": 55.2, "end": 78.0, "text": "Complete explanation finishes clearly."},
            {"start": 79.0, "end": 95.0, "text": "Optional extra detail runs long."},
            {"start": 96.0, "end": 108.0, "text": "Final late scene!"},
        ]
        ai_payload = json.dumps(
            {
                "clips": [
                    {"title": "Short Clip Expands", "start_time": 0.0, "end_time": 8.0, "hook_score": 90, "rationale": "hook", "layout_type": "solo"},
                    {"title": "Long Clip Trims Cleanly", "start_time": 40.0, "end_time": 105.0, "hook_score": 88, "rationale": "deep", "layout_type": "solo"},
                    {"title": "End Scene Expands Backward", "start_time": 96.0, "end_time": 108.0, "hook_score": 85, "rationale": "end", "layout_type": "solo"},
                ]
            }
        )
        with (
            patch.object(highlight_service.config, "has_setting", return_value=True),
            patch.object(highlight_service, "_call_gemini", return_value=ai_payload) as gemini,
        ):
            clips = highlight_service.detect_highlights({"segments": segments}, processing_mode="fast_cloud")

        prompt_sent = gemini.call_args.args[0]
        self.assertIn("between 20 and 50 seconds", prompt_sent)
        for clip in clips:
            dur = clip["end_time"] - clip["start_time"]
            self.assertGreaterEqual(dur, 20.0, clip)
            self.assertLessEqual(dur, 50.0, clip)
        self.assertEqual((clips[0]["start_time"], clips[0]["end_time"]), (0.0, 22.0))
        self.assertEqual((clips[1]["start_time"], clips[1]["end_time"]), (40.0, 78.0))
        self.assertNotEqual(
            clips[0]["end_time"] - clips[0]["start_time"],
            clips[1]["end_time"] - clips[1]["start_time"],
        )

    def test_heuristic_clips_stay_between_20_and_50s_according_to_scene(self) -> None:
        segments = [
            {"start": 0.0, "end": 12.0, "text": "Why nobody tells you this secret."},
            {"start": 12.2, "end": 25.0, "text": "Here is the exact proof today."},
            {"start": 30.0, "end": 44.0, "text": "Second biggest mistake everyone makes,"},
            {"start": 44.2, "end": 58.0, "text": "fix it immediately with one hack"},
            {"start": 58.3, "end": 73.0, "text": "because this saves hours every week."},
        ]
        with patch.object(highlight_service, "_call_ollama", side_effect=highlight_service.HighlightError("offline")):
            clips = highlight_service.detect_highlights({"segments": segments}, processing_mode="offline")
        self.assertGreaterEqual(len(clips), 2)
        for clip in clips:
            dur = clip["end_time"] - clip["start_time"]
            self.assertGreaterEqual(dur, 20.0)
            self.assertLessEqual(dur, 50.0)
        durations = [round(c["end_time"] - c["start_time"], 2) for c in clips]
        self.assertEqual(durations, [25.0, 43.0])

    def test_short_media_under_20s_does_not_fail(self) -> None:
        short_segments = [{"start": 0.0, "end": 11.5, "text": "Quick short clip."}]
        with patch.object(highlight_service, "_call_ollama", side_effect=highlight_service.HighlightError("offline")):
            clips = highlight_service.detect_highlights({"segments": short_segments}, processing_mode="offline")
        self.assertEqual(len(clips), 1)
        self.assertEqual((clips[0]["start_time"], clips[0]["end_time"]), (0.0, 11.5))


if __name__ == "__main__":
    unittest.main()
