from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from services import assemblyai_service, groq_whisper_service, transcription_service


def transcript(device: str, provider: str = "") -> dict:
    payload = {
        "language": "en",
        "duration": 2.0,
        "model": "test-model",
        "device": device,
        "words": [{"word": "hello", "start": 0.0, "end": 1.0}],
        "segments": [{"start": 0.0, "end": 1.0, "text": "hello"}],
        "text": "hello",
    }
    if provider:
        payload["provider"] = provider
    return payload


class TranscriptionRoutingTests(unittest.TestCase):
    def setUp(self) -> None:
        settings = patch.object(
            transcription_service.config,
            "get_setting",
            side_effect=lambda _key, default="": default,
        )
        settings.start()
        self.addCleanup(settings.stop)

    def test_offline_mode_uses_local_whisper_only(self) -> None:
        local = transcript("cpu")
        with (
            patch.object(transcription_service, "_transcribe_local", return_value=local) as local_call,
            patch.object(groq_whisper_service, "transcribe") as groq_call,
        ):
            result = transcription_service.transcribe("source.mp4", processing_mode="offline")

        self.assertEqual(result["device"], "cpu")
        self.assertEqual(result["provider"], "Local Whisper")
        local_call.assert_called_once()
        groq_call.assert_not_called()

    def test_fast_cloud_mode_uses_groq_and_preserves_schema(self) -> None:
        cloud = transcript("groq-cloud", "Groq")
        with (
            patch.object(groq_whisper_service, "transcribe", return_value=cloud) as groq_call,
            patch.object(transcription_service, "_transcribe_local") as local_call,
        ):
            result = transcription_service.transcribe("source.mp4", processing_mode="fast_cloud")

        self.assertIs(result, cloud)
        groq_call.assert_called_once()
        local_call.assert_not_called()
        self.assertEqual(set(result["words"][0]), {"word", "start", "end"})
        self.assertEqual(set(result["segments"][0]), {"start", "end", "text"})

    def test_runtime_processing_mode_routes_to_groq(self) -> None:
        cloud = transcript("groq-cloud", "Groq")
        with (
            patch.object(
                transcription_service.config,
                "get_setting",
                side_effect=lambda key, default="": "fast_cloud" if key == "processing_mode" else default,
            ),
            patch.object(groq_whisper_service, "transcribe", return_value=cloud) as groq_call,
        ):
            result = transcription_service.transcribe("source.mp4")

        self.assertEqual(result["device"], "groq-cloud")
        groq_call.assert_called_once()

    def test_groq_failure_is_reported_then_falls_back_to_local(self) -> None:
        messages = []
        local = transcript("cpu")
        with (
            patch.object(
                groq_whisper_service,
                "transcribe",
                side_effect=groq_whisper_service.GroqAuthenticationError("invalid key"),
            ),
            patch.object(transcription_service, "_transcribe_local", return_value=local) as local_call,
        ):
            result = transcription_service.transcribe(
                "source.mp4",
                processing_mode="fast_cloud",
                progress_cb=lambda message, _fraction: messages.append(message),
            )

        local_call.assert_called_once()
        self.assertTrue(any("Falling back to local Whisper" in message for message in messages))
        self.assertIn("Groq: invalid key", result["warnings"][0])

    def test_groq_failure_can_be_dispatched_as_terminal_error(self) -> None:
        with (
            patch.object(
                groq_whisper_service,
                "transcribe",
                side_effect=groq_whisper_service.GroqMissingApiKeyError("missing key"),
            ),
            patch.object(transcription_service, "_transcribe_local") as local_call,
        ):
            with self.assertRaisesRegex(transcription_service.TranscriptionError, "missing key"):
                transcription_service.transcribe(
                    "source.mp4",
                    processing_mode="fast_cloud",
                    fallback_to_local=False,
                )

        local_call.assert_not_called()

    def test_invalid_cloud_schema_falls_back_before_downstream_use(self) -> None:
        local = transcript("cpu")
        with (
            patch.object(groq_whisper_service, "transcribe", return_value={"words": [], "segments": []}),
            patch.object(transcription_service, "_transcribe_local", return_value=local),
        ):
            result = transcription_service.transcribe(
                "source.mp4",
                processing_mode="fast_cloud",
            )

        self.assertEqual(result["device"], "cpu")
        self.assertIn("returned no word timestamps", result["warnings"][0])

    def test_fallback_chain_groq_then_gemini_then_assemblyai(self) -> None:
        aai_payload = transcript("assemblyai-cloud", "Assembly AI")
        messages = []
        with (
            patch.object(
                transcription_service.config,
                "get_setting",
                side_effect=lambda k, d="": {
                    "groq_api_key": "gsk-test",
                    "gemini_api_key": "AIza-test",
                    "assemblyai_api_key": "aai-secret-xyz",
                }.get(k, d),
            ),
            patch.object(
                groq_whisper_service,
                "transcribe",
                side_effect=groq_whisper_service.GroqRateLimitError("429"),
            ),
            patch.object(
                transcription_service,
                "_transcribe_gemini_fast",
                side_effect=transcription_service.TranscriptionError("gemini 503"),
            ) as gemini_call,
            patch.object(
                assemblyai_service,
                "transcribe",
                return_value=aai_payload,
            ) as aai_call,
            patch.object(transcription_service, "_transcribe_local") as local_call,
        ):
            result = transcription_service.transcribe(
                "source.mp4",
                processing_mode="fast_cloud",
                progress_cb=lambda m, _f: messages.append(m),
            )

        gemini_call.assert_called_once()
        aai_call.assert_called_once()
        local_call.assert_not_called()
        self.assertEqual(result["provider"], "Assembly AI")
        self.assertIn("Transcription through Assembly AI", messages)
        self.assertTrue(all("aai-secret" not in m and "API" not in m for m in messages if "Transcription through" in m))


if __name__ == "__main__":
    unittest.main()
