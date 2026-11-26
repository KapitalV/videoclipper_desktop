from __future__ import annotations

import json
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
from fastapi.testclient import TestClient


class JobEventTests(unittest.TestCase):
    def test_running_job_replays_then_follows_without_gaps_or_duplicates(self):
        job = app.Job("test", "pipeline")
        job.emit({"type": "clip", "clip": {"id": "first", "status": "ready"}})
        stream = job.iter_events()
        self.assertEqual(next(stream)["event_id"], 1)
        job.emit({"type": "stage", "progress": 0.7})
        self.assertEqual(next(stream)["event_id"], 2)
        stream.close()  # disconnect
        job.emit({"type": "clip", "clip": {"id": "second", "status": "error"}})
        app.jobs.finish(job, result={"ready_clips": 1, "failed_clips": 1, "total_clips": 2})
        recovered = list(job.iter_events(2))
        self.assertEqual([event["event_id"] for event in recovered], [3, 4])
        self.assertEqual(recovered[-1]["failed_clips"], 1)

    def test_concurrent_producer_preserves_every_event(self):
        job = app.Job("concurrent", "pipeline")
        def produce():
            for i in range(5000):
                job.emit({"type": "stage", "progress": i / 5000})
            app.jobs.finish(job)
        worker = threading.Thread(target=produce)
        worker.start()
        events = list(job.iter_events())
        worker.join(timeout=2)
        self.assertEqual([e["event_id"] for e in events], list(range(1, 5002)))

    def test_error_terminal_preserves_last_failure_counts(self):
        job = app.Job("failed", "pipeline")
        job.emit({"type": "clip", "ready_clips": 0, "failed_clips": 2, "total_clips": 2})
        app.jobs.finish(job, error="All clips failed")
        event = job.events[-1]
        self.assertEqual((event["type"], event["failed_clips"], event["total_clips"]), ("error", 2, 2))

    def test_waiting_subscriber_wakes_when_first_event_arrives(self):
        job = app.Job("waiting", "pipeline")
        started = threading.Event()
        delivered = threading.Event()
        events = []
        def consume():
            started.set()
            events.extend(job.iter_events())
            delivered.set()
        reader = threading.Thread(target=consume, daemon=True)
        reader.start()
        self.assertTrue(started.wait(timeout=1))
        job.emit({"type": "clip", "clip": {"status": "ready"}})
        app.jobs.finish(job)
        self.assertTrue(delivered.wait(timeout=2))
        reader.join(timeout=1)
        self.assertEqual([e["event_id"] for e in events], [1, 2])

    def test_endpoint_supports_query_and_last_event_id_cursors(self):
        job = app.Job("http", "pipeline")
        for i in range(3):
            job.emit({"type": "stage", "progress": i / 3})
        app.jobs.finish(job)
        # No lifespan context: never initialize the user's database/license.
        client = TestClient(app.app)
        with patch.object(app.jobs, "get", return_value=job):
            for query, headers, expected in (("", {}, [1, 2, 3, 4]), ("?after_event_id=1", {"Last-Event-ID": "2"}, [3, 4])):
                response = client.get("/api/jobs/http/events" + query, headers=headers)
                self.assertEqual(response.status_code, 200)
                events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
                self.assertEqual([e["event_id"] for e in events], expected)
                self.assertIn("id: 4\n", response.text)
            for cursor in ("bad", "999", "-1"):
                self.assertEqual(client.get(f"/api/jobs/http/events?after_event_id={cursor}").status_code, 422)


if __name__ == "__main__":
    unittest.main()
