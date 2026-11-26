from __future__ import annotations

import base64
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PrivateFormat, NoEncryption

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from license_server import app as license_app
from license_server.key_utils import InvalidLicenseKey, generate_license_key, hash_license_key, normalize_license_key


class FakeRepository:
    def __init__(self):
        self.rows = []
        self.activation = {"ok": True, "license": {"id": "license-id", "key_last4": "ABCD", "customer_name": "Ada", "customer_email": "ada@example.com", "status": "active"}}

    def insert_license(self, row):
        self.rows.append(dict(row))
        return {"id": "generated-id", **row}

    def activate(self, **values):
        return self.activation

    def validate(self, **values):
        return self.activation

    def deactivate(self, **values):
        return self.activation


class LicenseServerTests(unittest.TestCase):
    def setUp(self):
        self.repo = FakeRepository()
        self.private = Ed25519PrivateKey.generate()
        private = base64.b64encode(self.private.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())).decode("ascii")
        self.env = patch.dict(os.environ, {"LICENSE_ADMIN_TOKEN": "admin-test-token", "LICENSE_KEY_HASH_PEPPER": "pepper", "LICENSE_RECEIPT_PRIVATE_KEY": private}, clear=False)
        self.env.start()
        license_app._repository = self.repo
        self.client = TestClient(license_app.app)

    def tearDown(self):
        license_app._repository = None
        self.env.stop()

    def test_key_format_round_trip(self):
        key = generate_license_key()
        self.assertEqual(normalize_license_key(key), key)
        self.assertEqual(len(hash_license_key(key)), 64)
        with self.assertRaises(InvalidLicenseKey):
            normalize_license_key("ELEC-0000-0000")

    def test_admin_generation_stores_customer_fields_and_returns_key_once(self):
        response = self.client.post(
            "/v1/licenses/generate",
            headers={"X-Admin-Token": "admin-test-token"},
            json={"customer_name": "Ada Lovelace", "customer_email": "Ada@Example.com", "count": 2},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["licenses"]), 2)
        self.assertEqual(self.repo.rows[0]["customer_email"], "ada@example.com")
        self.assertEqual(self.repo.rows[0]["status"], "active")
        self.assertFalse(self.repo.rows[0]["is_universal"])
        self.assertNotIn("service_role", response.text)

    def test_device_bound_activation_payload_and_errors(self):
        payload = {
            "license_key": generate_license_key(),
            "device_fingerprint": "a" * 64,
            "instance_id": "instance-1234",
        }
        response = self.client.post("/v1/licenses/activate", json=payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["license"]["customer_email"], "ada@example.com")
        receipt = response.json()["receipt"]
        raw = base64.b64decode(receipt["payload"])
        self.private.public_key().verify(base64.b64decode(receipt["signature"]), raw)
        claims = json.loads(raw)
        self.assertEqual(claims["fingerprint_id"], payload["device_fingerprint"])
        self.assertEqual(claims["instance_id"], payload["instance_id"])
        self.assertEqual(claims["offline_until"] - claims["issued_at"], 7 * 86400)
        self.assertNotIn(payload["license_key"], raw.decode())

        self.repo.activation = {"ok": False, "code": "DEVICE_MISMATCH"}
        response = self.client.post("/v1/licenses/validate", json=payload)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"]["error"], "DEVICE_MISMATCH")

    def test_post_update_receipt_binds_verified_application_version(self):
        response = self.client.post("/v1/licenses/validate", json={"license_key": generate_license_key(),
            "device_fingerprint": "a" * 64, "instance_id": "instance-1234", "app_version": "1.0.1"})
        self.assertEqual(response.status_code, 200)
        claims = json.loads(base64.b64decode(response.json()["receipt"]["payload"]))
        self.assertEqual(claims["app_version"], "1.0.1")

    def test_missing_signing_key_fails_closed(self):
        with patch.dict(os.environ, {"LICENSE_RECEIPT_PRIVATE_KEY": ""}):
            response = self.client.post("/v1/licenses/activate", json={"license_key": generate_license_key(),
                "device_fingerprint": "a" * 64, "instance_id": "instance-1234"})
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("receipt", response.json())

    def test_storage_errors_do_not_disclose_secret_database_error_text(self):
        from license_server.supabase_client import SupabaseError
        with patch.object(self.repo, "activate", side_effect=SupabaseError("duplicate key SECRET-CUSTOMER-KEY; server-token=secret")):
            response = self.client.post("/v1/licenses/activate", json={"license_key": generate_license_key(),
                "device_fingerprint": "a" * 64, "instance_id": "instance-1234"})
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("secret", response.text.lower())

    def test_deactivation_returns_invalid_session(self):
        payload = {
            "license_key": generate_license_key(),
            "device_fingerprint": "b" * 64,
            "instance_id": "instance-5678",
        }
        response = self.client.post("/v1/licenses/deactivate", json=payload)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["valid"])

    def test_shared_key_provisioning_is_disabled_even_for_admin(self):
        owner = {"customer_name": "Test Owner", "customer_email": "owner@example.com"}
        self.assertEqual(self.client.post('/v1/licenses/shared', json=owner).status_code, 401)
        self.assertEqual(self.repo.rows, [])
        response = self.client.post('/v1/licenses/shared', json=owner,
                                    headers={"X-Admin-Token": "admin-test-token"})
        self.assertEqual(response.status_code, 410)
        self.assertEqual(response.json()['detail']['error'], 'SHARED_LICENSE_DISABLED')
        self.assertIn('/v1/licenses/generate', response.json()['detail']['message'])
        self.assertEqual(self.repo.rows, [])

    def test_public_shared_key_is_revoked_before_database_access(self):
        self.assertEqual(normalize_license_key('elec-tro1-2345-6789'), 'ELECTRO123456789')
        with self.assertRaises(InvalidLicenseKey):
            normalize_license_key('ELECTRO123456788')
        for action in ('activate', 'validate'):
            for key in ('ELECTRO123456789', 'elec-tro1-2345-6789'):
                with self.subTest(action=action, key=key), patch.object(self.repo, action) as operation:
                    response = self.client.post('/v1/licenses/' + action, json={
                        "license_key": key, "device_fingerprint": "a" * 64, "instance_id": "instance-1234"})
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(response.json()['detail']['error'], 'REVOKED')
                    operation.assert_not_called()

    def test_legacy_shared_helpers_cannot_prepare_shared_grants(self):
        from license_server.manage import shared_row, seed_sql
        with self.assertRaisesRegex(ValueError, '/v1/licenses/generate'):
            shared_row("O'Connor", "owner@example.com")
        with self.assertRaisesRegex(ValueError, '/v1/licenses/generate'):
            seed_sql({"license_key": "ELECTRO123456789"})

    def test_legacy_shared_cli_fails_before_database_or_file_access(self):
        from license_server.manage import main
        for command in ('seed', 'seed-sql'):
            argv = ['manage', command, '--name', 'Owner', '--email', 'owner@example.com']
            if command == 'seed-sql':
                argv += ['--output', 'never-created.sql']
            with patch.object(sys, 'argv', argv), patch('license_server.manage.SupabaseLicenseRepository.from_env') as repo, patch('builtins.print') as output:
                self.assertEqual(main(), 1)
                self.assertIn('/v1/licenses/generate', output.call_args.args[0])
                repo.assert_not_called()

    def test_third_device_reports_limit_and_recovery_instruction(self):
        self.repo.activation = {"ok": False, "code": "DEVICE_LIMIT_REACHED"}
        response = self.client.post('/v1/licenses/activate', json={
            "license_key": generate_license_key(), "device_fingerprint": "c" * 64, "instance_id": "instance-third"})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['detail']['error'], 'DEVICE_LIMIT_REACHED')
        self.assertIn('two devices', response.json()['detail']['message'])
        self.assertIn('Deactivate one', response.json()['detail']['message'])

    def test_setup_check_requires_two_device_policy(self):
        from license_server.manage import check
        from license_server.supabase_client import SupabaseError
        from unittest.mock import Mock
        repo = Mock()
        repo._request.side_effect = [[], [], {"schema_version": 2}]
        with self.assertRaisesRegex(SupabaseError, '004_revoke_public_shared_key'):
            check(repo)
        repo._request.side_effect = [[], [], {
            "schema_version": 3, "normal_device_limit": 2, "universal_device_limit": None}]
        with self.assertRaisesRegex(SupabaseError, '004_revoke_public_shared_key'):
            check(repo)
        repo._request.side_effect = [[], [], {
            "schema_version": 4, "normal_device_limit": 2, "universal_device_limit": 0}]
        repo.activate.return_value = repo.validate.return_value = repo.deactivate.return_value = {
            "ok": False, "code": "NOT_FOUND"}
        self.assertEqual(check(repo)['normal_device_limit'], 2)


if __name__ == "__main__":
    unittest.main()
