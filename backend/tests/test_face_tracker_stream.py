from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from services import face_tracker


class PartialReadStream(io.BytesIO):
    def read(self, size: int = -1) -> bytes:
        if size > 0:
            size = min(size, 4096)
        return super().read(size)


class FakeProcess:
    def __init__(self, stdout_bytes: bytes) -> None:
        self.stdout = PartialReadStream(stdout_bytes)
        self.stderr = io.BytesIO()
        self.returncode = None
        self.terminated = False
        self.killed = False

    def wait(self, timeout=None):
        self.returncode = 0
        return 0

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = 0

    def kill(self):
        self.killed = True
        self.returncode = -9


class FaceTrackerStreamTests(unittest.TestCase):
    def test_streams_partial_raw_buffers_without_jpeg_files(self) -> None:
        frame = bytes([23]) * face_tracker.FRAME_BYTES
        process = FakeProcess(frame + frame)
        boxes = [
            [(0.25, 0.4, 0.2, 0.2)],
            [(0.75, 0.4, 0.3, 0.3), (0.2, 0.4, 0.1, 0.1)],
        ]
        with (
            patch.object(face_tracker.subprocess, "Popen", return_value=process) as popen,
            patch.object(face_tracker, "_detect_mediapipe_rgb", side_effect=boxes) as detect,
        ):
            detections = face_tracker.track_speaker_coordinates_stream(
                "source.mp4", 4.0, 1.0, "ffmpeg.exe"
            )

        command = popen.call_args.args[0]
        self.assertIn("rawvideo", command)
        self.assertIn("rgb24", command)
        self.assertIn("fps=2.0,scale=320:180", command)
        self.assertFalse(any("jpg" in item.lower() for item in command))
        self.assertEqual(detect.call_count, 2)
        self.assertEqual(detect.call_args.args[0].shape, (180, 320, 3))
        self.assertEqual(detections[0], (0.0, (0.25, 0.4), None))
        self.assertEqual(detections[1], (0.5, (0.75, 0.4), (0.2, 0.4)))
        self.assertTrue(process.stdout.closed)
        self.assertTrue(process.stderr.closed)

    def test_terminates_pipe_when_detection_raises(self) -> None:
        process = FakeProcess(bytes([0]) * face_tracker.FRAME_BYTES)
        with (
            patch.object(face_tracker.subprocess, "Popen", return_value=process),
            patch.object(face_tracker, "_detect_mediapipe_rgb", side_effect=RuntimeError("boom")),
        ):
            with self.assertRaisesRegex(RuntimeError, "boom"):
                face_tracker.track_speaker_coordinates_stream(
                    "source.mp4", 0.0, 1.0, "ffmpeg.exe"
                )

        self.assertTrue(process.terminated)
        self.assertFalse(process.killed)

    def test_crop_plan_uses_real_source_geometry_and_scalar_split_ema(self) -> None:
        detections = [
            (index / face_tracker.SAMPLE_FPS, (0.3, 0.45), (0.7, 0.45))
            for index in range(16)
        ]
        with (
            patch.object(face_tracker, "_probe_source_geometry", return_value=(1920, 1080)),
            patch.object(face_tracker, "track_speaker_coordinates_stream", return_value=detections),
        ):
            plan = face_tracker.track_clip("source.mp4", 0.0, 8.0)

        self.assertEqual(plan["layout"], "split")
        self.assertEqual(plan["source"], {"w": 1920, "h": 1080})
        self.assertEqual(plan["crop"]["axis"], "x")
        self.assertIsInstance(plan["split"]["a"][0][1], float)
        self.assertIsInstance(plan["split"]["b"][0][1], float)


if __name__ == "__main__":
    unittest.main()
