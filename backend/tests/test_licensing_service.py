from __future__ import annotations

import base64
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

BACKEND_DIR = Path(__file__).resolve().parents[1]
for directory in (BACKEND_DIR, BACKEND_DIR.parent):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

from services import licensing_service as licensing
from license_server.receipts import sign_receipt


class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code, self._payload = status_code, payload

    def json(self):
        return self._payload


class LicensingServiceTests(unittest.TestCase):
    def setUp(self):
        self.private = Ed25519PrivateKey.generate()
        public = base64.b64encode(self.private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode("ascii")
        (BACKEND_DIR.parent / "build").mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="license-tests-", dir=BACKEND_DIR.parent / "build")
        self.vault_path = Path(self.temp.name) / ".license_vault"
        self.patches = [
            patch.object(licensing.config, "LICENSE_VAULT_PATH", self.vault_path),
            patch.object(licensing.config, "APP_VERSION", "1.0.0"),
            patch.object(licensing.config, "RELEASE_CONFIG", {"license_api_url": "https://license.example", "license_public_key": public}, create=True),
            patch.object(licensing, "hardware_fingerprint", return_value="a" * 64),
        ]
        for mocked in self.patches:
            mocked.start()
        licensing._set_state(False, "none", {})
        self.key = "ABCD-2345-EFGH-JKLM"
        self.instance_id = "instance-1234"

    def tearDown(self):
        for mocked in reversed(self.patches):
            mocked.stop()
        self.temp.cleanup()

    def response(self, version="1.0.0", **changes):
        device = SimpleNamespace(license_key=self.key, device_fingerprint="a" * 64, instance_id=self.instance_id, app_version=version)
        data = {"id": "license-id", "status": "active", "customer_email": "ada@example.com", "expires_at": "2099-01-01T00:00:00Z"}
        receipt = sign_receipt(data, device, self.private)
        if changes:
            claims = json.loads(base64.b64decode(receipt["payload"]))
            claims.update(changes)
            raw = json.dumps(claims).encode()
            receipt = {"payload": base64.b64encode(raw).decode(), "signature": base64.b64encode(self.private.sign(raw)).decode()}
        return {"valid": True, "license": data, "receipt": receipt}

    def activated(self, version="1.0.0"):
        licensing._apply_server_response(self.response(version), key=self.key, instance_id=self.instance_id, source="server")

    def test_plain_flags_and_future_activation_timestamp_are_not_a_license(self):
        forged = {"provider": licensing.LICENSE_PROVIDER, "license_key": self.key, "instance_id": self.instance_id,
                  "fingerprint_id": "a" * 64, "activated_at": "9999999999", "valid": True, "meta": {"status": "active"},
                  "last_license_verified_app_version": "1.0.0"}
        licensing.security.save_vault(self.vault_path, forged)
        licensing.initialize()
        self.assertFalse(licensing.is_licensed())
        self.assertTrue(licensing.serialized_state()["has_activation"])
        self.assertTrue(licensing.serialized_state()["needs_verification"])

    def test_old_provider_is_rejected(self):
        with patch.object(licensing, "_cached_vault", return_value={"license_key": "OLD", "instance_id": "old"}):
            licensing.initialize()
        self.assertFalse(licensing.is_licensed())
        self.assertFalse(licensing.serialized_state()["has_activation"])

    def test_activation_requires_valid_signed_server_receipt(self):
        with patch.object(licensing, "_instance_id", return_value=self.instance_id), patch("services.licensing_service.httpx.post", return_value=FakeResponse(200, self.response())) as post:
            result = licensing.activate(self.key)
        self.assertTrue(result["valid"])
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["app_version"], "1.0.0")
        self.assertEqual(payload["device_fingerprint"], "a" * 64)
        self.assertNotIn("MachineGuid", str(payload))
        self.assertNotIn(self.key, str(licensing.serialized_state()))

    def test_server_boolean_without_receipt_is_rejected(self):
        with patch("services.licensing_service.httpx.post", return_value=FakeResponse(200, {"valid": True, "license": {"status": "active"}})):
            with self.assertRaises(licensing.LicenseError):
                licensing.activate(self.key)
        self.assertFalse(licensing.is_licensed())

    def test_network_failure_uses_authentic_current_version_receipt(self):
        self.activated()
        with patch("services.licensing_service.httpx.post", side_effect=licensing.httpx.ConnectError("offline")):
            result = licensing.revalidate()
        self.assertTrue(result["valid"])
        self.assertEqual(result["source"], "cache")

    def test_service_unavailable_preserves_activation_and_offline_grace(self):
        self.activated()
        with patch("services.licensing_service.httpx.post", return_value=FakeResponse(503, {"detail": "unavailable"})):
            result = licensing.revalidate()
        self.assertTrue(result["valid"])
        self.assertTrue(self.vault_path.exists())

    def test_service_auth_route_errors_preserve_existing_key(self):
        for status in (401, 403, 404, 422):
            with self.subTest(status=status):
                self.activated()
                with patch("services.licensing_service.httpx.post", return_value=FakeResponse(status, {"detail": "misconfigured proxy"})):
                    licensing.revalidate()
                self.assertFalse(licensing.is_licensed())
                self.assertTrue(licensing.serialized_state()["has_activation"])
                self.assertEqual(licensing._cached_vault()["license_key"], self.key)

    def test_rate_limit_preserves_authentic_offline_receipt(self):
        self.activated()
        with patch("services.licensing_service.httpx.post", return_value=FakeResponse(429, {"detail": "slow down"})):
            licensing.revalidate()
        self.assertTrue(licensing.is_licensed())
        self.assertTrue(self.vault_path.exists())

    def test_server_revocation_clears_receipt_and_offline_grace(self):
        self.activated()
        response = FakeResponse(400, {"detail": {"error": "REVOKED", "message": "revoked"}})
        with patch("services.licensing_service.httpx.post", return_value=response):
            licensing.revalidate()
        self.assertFalse(licensing.is_licensed())
        self.assertFalse(licensing.serialized_state()["has_activation"])
        self.assertFalse(self.vault_path.exists())

    def test_new_version_verifies_existing_key_once_and_next_startup_skips_page(self):
        self.activated()
        with patch.object(licensing.config, "APP_VERSION", "1.0.1"):
            licensing.initialize()
            state = licensing.serialized_state()
            self.assertFalse(state["valid"])
            self.assertTrue(state["needs_verification"])
            self.assertEqual(state["last_license_verified_app_version"], "1.0.0")
            response = FakeResponse(200, self.response("1.0.1"))
            with patch("services.licensing_service.httpx.post", return_value=response) as post:
                licensing.revalidate()
            self.assertEqual(post.call_args.kwargs["json"]["license_key"], self.key)
            self.assertEqual(post.call_args.kwargs["json"]["instance_id"], self.instance_id)
            self.assertTrue(licensing.is_licensed())
            licensing.initialize()
            self.assertFalse(licensing.serialized_state()["needs_verification"])
            self.assertEqual(licensing.serialized_state()["last_license_verified_app_version"], "1.0.1")

    def test_offline_new_version_keeps_key_and_requires_online_verification(self):
        self.activated()
        with patch.object(licensing.config, "APP_VERSION", "1.0.1"), patch("services.licensing_service.httpx.post", side_effect=licensing.httpx.ConnectError("offline")):
            licensing.revalidate()
        self.assertFalse(licensing.is_licensed())
        self.assertTrue(licensing.serialized_state()["has_activation"])
        self.assertEqual(licensing._cached_vault()["license_key"], self.key)

    def test_forged_local_version_cannot_skip_post_update_verification(self):
        self.activated()
        vault = licensing._cached_vault()
        vault["last_license_verified_app_version"] = "1.0.1"
        licensing.security.save_vault(self.vault_path, vault)
        with patch.object(licensing.config, "APP_VERSION", "1.0.1"):
            licensing.initialize()
        self.assertFalse(licensing.is_licensed())
        self.assertEqual(licensing.serialized_state()["last_license_verified_app_version"], "1.0.0")

    def test_tampered_signature_wrong_device_and_future_issued_receipt_are_rejected(self):
        tampered = self.response()["receipt"]
        tampered["signature"] = base64.b64encode(b"x" * 64).decode()
        for receipt in (tampered, self.response(fingerprint_id="b" * 64)["receipt"], self.response(issued_at=time.time() + 600)["receipt"]):
            with self.subTest(receipt=receipt["signature"][:8]):
                with self.assertRaises(licensing.LicenseError):
                    licensing._verify_receipt(receipt, key=self.key, instance_id=self.instance_id)

    def test_session_expires_without_restart_even_if_wall_clock_is_rolled_back(self):
        self.activated()
        with patch.object(licensing.time, "monotonic", return_value=time.monotonic() + 8 * 86400), patch.object(licensing.time, "time", return_value=time.time() - 86400):
            self.assertFalse(licensing.is_licensed())
            self.assertTrue(licensing.serialized_state()["needs_verification"])

    def test_packaged_endpoint_ignores_editable_settings_and_requires_https(self):
        with patch.object(licensing.sys, "frozen", True, create=True), patch.object(licensing.config, "get_setting", return_value="http://evil.example") as setting:
            self.assertEqual(licensing._api_url(), "https://license.example")
            setting.assert_not_called()
            with patch.object(licensing.config, "RELEASE_CONFIG", {"license_api_url": "http://127.0.0.1:8787"}):
                with self.assertRaises(licensing.LicenseError):
                    licensing._api_url()


if __name__ == "__main__":
    unittest.main()
