"""Private API key/header checks with fake credentials and no network access."""
from __future__ import annotations

import base64
import contextlib
import io
import json
import os
import unittest
from unittest.mock import patch

import httpx

from license_server import app as license_app
from license_server import manage
from license_server.supabase_client import SupabaseError, SupabaseLicenseRepository


def jwt(role: str) -> str:
    """An unsigned test fixture, never a usable Supabase credential."""
    def encoded(value: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")
    return f"{encoded({'alg': 'HS256', 'typ': 'JWT'})}.{encoded({'role': role})}.testsignature"


class SupabaseClientTests(unittest.TestCase):
    modern = "sb_secret_TEST_FIXTURE_NOT_A_REAL_KEY"
    url = "https://unit-test-project.supabase.co"

    def test_modern_secret_uses_apikey_without_bearer(self):
        repo = SupabaseLicenseRepository(self.url, self.modern)
        with patch("license_server.supabase_client.httpx.request", return_value=httpx.Response(200, json={})) as request:
            repo._request("POST", "rpc/activate_license", json={})
        headers = request.call_args.kwargs["headers"]
        self.assertEqual(headers["apikey"], self.modern)
        self.assertNotIn("Authorization", headers)

    def test_legacy_service_role_jwt_retains_both_headers(self):
        key = jwt("service_role")
        repo = SupabaseLicenseRepository(self.url, key)
        with patch("license_server.supabase_client.httpx.request", return_value=httpx.Response(200, json={})) as request:
            repo._request("POST", "rpc/activate_license", json={})
        headers = request.call_args.kwargs["headers"]
        self.assertEqual(headers["apikey"], key)
        self.assertEqual(headers["Authorization"], f"Bearer {key}")

    def test_preferred_environment_key_wins_over_legacy(self):
        with patch.dict(os.environ, {"SUPABASE_URL": self.url, "SUPABASE_SECRET_KEY": self.modern,
                                     "SUPABASE_SERVICE_ROLE_KEY": jwt("service_role")}, clear=True):
            repo = SupabaseLicenseRepository.from_env()
            self.assertEqual(repo._headers["apikey"], self.modern)
            self.assertNotIn("Authorization", repo._headers)
            self.assertTrue(license_app.health()["supabase_configured"])

    def test_blank_preferred_key_uses_legacy_environment_fallback(self):
        key = jwt("service_role")
        with patch.dict(os.environ, {"SUPABASE_URL": self.url, "SUPABASE_SECRET_KEY": "  ",
                                     "SUPABASE_SERVICE_ROLE_KEY": key}, clear=True):
            repo = SupabaseLicenseRepository.from_env()
            self.assertEqual(repo._headers["Authorization"], f"Bearer {key}")
            self.assertTrue(license_app.health()["supabase_configured"])

    def test_publishable_anon_malformed_or_missing_keys_fail_without_disclosure(self):
        for key in ["sb_publishable_TEST_FIXTURE", jwt("anon"), "malformed-test-key", ""]:
            with self.subTest(key_type=key.split("_")[0]):
                with patch.dict(os.environ, {"SUPABASE_URL": self.url, "SUPABASE_SECRET_KEY": key}, clear=True):
                    with self.assertRaises(SupabaseError) as failure:
                        SupabaseLicenseRepository.from_env()
                    if key:
                        self.assertNotIn(key, str(failure.exception))
                    self.assertFalse(license_app.health()["supabase_configured"])
        with patch.dict(os.environ, {"SUPABASE_SECRET_KEY": self.modern}, clear=True):
            self.assertFalse(SupabaseLicenseRepository.is_configured())

    def test_invalid_preferred_key_does_not_silently_use_legacy(self):
        with patch.dict(os.environ, {"SUPABASE_URL": self.url, "SUPABASE_SECRET_KEY": "sb_publishable_TEST_FIXTURE",
                                     "SUPABASE_SERVICE_ROLE_KEY": jwt("service_role")}, clear=True):
            with self.assertRaises(SupabaseError):
                SupabaseLicenseRepository.from_env()

    def test_setup_command_accepts_either_server_key_without_logging_it(self):
        for variable, key in [("SUPABASE_SECRET_KEY", self.modern), ("SUPABASE_SERVICE_ROLE_KEY", jwt("service_role"))]:
            with patch.dict(os.environ, {"SUPABASE_URL": self.url, variable: key,
                                         "LICENSE_ADMIN_TOKEN": "TEST_ADMIN_TOKEN"}, clear=True), \
                    patch("sys.argv", ["manage", "check"]), patch.object(manage, "load_dotenv"), \
                    patch.object(manage, "check", return_value={"connected": True}) as check:
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(manage.main(), 0)
                check.assert_called_once()
                self.assertNotIn(key, output.getvalue())

    def test_remote_errors_do_not_disclose_credentials(self):
        repo = SupabaseLicenseRepository(self.url, self.modern)
        response = httpx.Response(401, json={"message": f"Invalid key: {self.modern}"})
        with patch("license_server.supabase_client.httpx.request", return_value=response):
            with self.assertRaises(SupabaseError) as failure:
                repo._request("GET", "licenses")
        self.assertNotIn(self.modern, str(failure.exception))
        self.assertIn("401", str(failure.exception))
        with patch("license_server.supabase_client.httpx.request", side_effect=httpx.ConnectError(self.modern)):
            with self.assertRaises(SupabaseError) as failure:
                repo._request("GET", "licenses")
        self.assertNotIn(self.modern, str(failure.exception))


if __name__ == "__main__":
    unittest.main()
