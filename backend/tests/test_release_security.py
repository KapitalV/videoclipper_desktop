from __future__ import annotations
import logging
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi.testclient import TestClient
import app
import config
from utils.release_logging import RedactingFormatter


class ReleaseApiSecurityTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app.app)

    def test_all_api_requests_require_launch_token(self):
        with patch.object(config, "ENGINE_TOKEN", "unpredictable-session"), patch.object(config, "PACKAGED", True):
            self.assertEqual(self.client.get("/api/license/status").status_code, 401)
            self.assertEqual(self.client.post("/api/settings", json={"values": {}}).status_code, 401)
            self.assertEqual(self.client.get("/api/license/status?session=unpredictable-session").status_code, 401)
            with patch.object(app.licensing_service, "serialized_state", return_value={"valid": False}):
                response = self.client.get("/api/license/status", headers={"X-Electro-Token": "unpredictable-session"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["cache-control"], "no-store")

    def test_browser_origin_rejected_even_with_token(self):
        with patch.object(config, "ENGINE_TOKEN", "session"):
            response = self.client.get("/api/license/status", headers={"Origin": "https://attacker.example", "X-Electro-Token": "session"})
            self.assertEqual(response.status_code, 403)

    def test_packaged_engine_without_supervisor_fails_closed(self):
        with patch.object(config, "ENGINE_TOKEN", ""), patch.object(config, "PACKAGED", True):
            self.assertEqual(self.client.get("/api/health").status_code, 503)

    def test_docs_are_disabled(self):
        for path in ("/docs", "/redoc", "/openapi.json"):
            self.assertEqual(self.client.get(path).status_code, 404)

    def test_sensitive_http_errors_are_redacted(self):
        record = logging.LogRecord("test", logging.WARNING, "", 1,
            "https://api.example/?key=provider-secret&session=session-secret ABCD-1234-EFGH-5678", (), None)
        text = RedactingFormatter().format(record)
        for value in ("provider-secret", "session-secret", "ABCD-1234-EFGH-5678"):
            self.assertNotIn(value, text)


if __name__ == "__main__":
    unittest.main()
