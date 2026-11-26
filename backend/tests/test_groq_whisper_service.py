from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from services import groq_whisper_service as service


VALID_RESPONSE = {
    "language": "en",
    "duration": 2.5,
    "text": "Hello world",
    "segments": [{"start": 0.0, "end": 2.5, "text": "Hello world"}],
    "words": [
        {"word": "Hello", "start": 0.0, "end": 1.0},
        {"word": "world", "start": 1.1, "end": 2.5},
    ],
}


class FakeStatusError(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


class FakeTranscriptions:
    def __init__(self, failures: int = 0) -> None:
        self.failures = failures
        self.calls = []

    def create(self, **request):
        self.calls.append(request)
        if len(self.calls) <= self.failures:
            raise FakeStatusError(429)
        return VALID_RESPONSE


class FakeClient:
    def __init__(self, failures: int = 0) -> None:
        self.transcriptions = FakeTranscriptions(failures)
        self.audio = SimpleNamespace(transcriptions=self.transcriptions)


class GroqWhisperServiceTests(unittest.TestCase):
    def test_normalizes_top_level_word_and_segment_timestamps(self) -> None:
        result = service.normalize_groq_response(VALID_RESPONSE)

        self.assertEqual(
            result["segments"],
            [{"start": 0.0, "end": 2.5, "text": "Hello world"}],
        )
        self.assertEqual(
            result["words"],
            [
                {"word": "Hello", "start": 0.0, "end": 1.0},
                {"word": "world", "start": 1.1, "end": 2.5},
            ],
        )
        self.assertEqual(result["model"], "whisper-large-v3")
        self.assertEqual(result["device"], "groq-cloud")

    def test_normalizes_sdk_style_objects(self) -> None:
        response = SimpleNamespace(
            language="hi",
            duration=1.25,
            text="namaste",
            segments=[SimpleNamespace(start=0, end=1.25, text="namaste")],
            words=[SimpleNamespace(word="namaste", start=0, end=1.25)],
        )

        result = service.normalize_groq_response(response)

        self.assertEqual(result["language"], "hi")
        self.assertEqual(result["words"][0], {"word": "namaste", "start": 0.0, "end": 1.25})

    def test_missing_api_key_raises_specific_error(self) -> None:
        with patch.object(service.config, "get_setting", return_value=""):
            with self.assertRaises(service.GroqMissingApiKeyError):
                service.GroqWhisperClient()

    def test_retries_429_with_exponential_backoff_and_jitter(self) -> None:
        fake_client = FakeClient(failures=2)
        delays = []
        client = service.GroqWhisperClient(
            api_key="test-key",
            client=fake_client,
            sleep_fn=delays.append,
            jitter_fn=lambda _low, _high: 0.25,
        )
        with tempfile.TemporaryDirectory(dir="D:\\CodexTemp\\electroshorts") as folder:
            audio_path = Path(folder) / "audio.mp3"
            audio_path.write_bytes(b"test audio")
            result = client.transcribe_file(audio_path)

        self.assertEqual(delays, [1.25, 2.25])
        self.assertEqual(len(fake_client.transcriptions.calls), 3)
        request = fake_client.transcriptions.calls[-1]
        self.assertEqual(request["model"], "whisper-large-v3")
        self.assertEqual(request["response_format"], "verbose_json")
        self.assertEqual(request["timestamp_granularities"], ["word", "segment"])
        self.assertEqual(result["words"][0]["word"], "Hello")

    def test_rejects_an_upload_larger_than_25_mb_before_request(self) -> None:
        fake_client = FakeClient()
        client = service.GroqWhisperClient(api_key="test-key", client=fake_client)
        with tempfile.TemporaryDirectory(dir="D:\\CodexTemp\\electroshorts") as folder:
            audio_path = Path(folder) / "oversized.mp3"
            with audio_path.open("wb") as handle:
                handle.seek(service.MAX_UPLOAD_BYTES)
                handle.write(b"x")
            with self.assertRaises(service.GroqAudioTooLargeError):
                client.transcribe_file(audio_path)

        self.assertEqual(fake_client.transcriptions.calls, [])

    def test_oversized_flac_is_recompressed_before_chunking(self) -> None:
        with tempfile.TemporaryDirectory(dir="D:\\CodexTemp\\electroshorts") as folder:
            work_dir = Path(folder)
            source = work_dir / "source.mp4"
            source.write_bytes(b"source")

            def fake_extract(_source: Path, destination: Path, *, mp3: bool = False) -> None:
                destination.write_bytes(b"m" * (50 if mp3 else 200))

            with (
                patch.object(service, "MAX_UPLOAD_BYTES", 100),
                patch.object(service, "_probe_duration", return_value=600.0),
                patch.object(service, "_extract_audio", side_effect=fake_extract),
            ):
                chunks, duration = service.prepare_audio_chunks(str(source), work_dir)

        self.assertEqual(duration, 600.0)
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0].path.name, "audio-64k.mp3")


if __name__ == "__main__":
    unittest.main()
