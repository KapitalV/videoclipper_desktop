from __future__ import annotations

from contextlib import ExitStack
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
for directory in (ROOT, ROOT / "backend"):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

from scripts import dev_engine as runner


class DevSerialRunnerTests(unittest.TestCase):
    def setUp(self):
        self.patches = ExitStack()
        self.addCleanup(self.patches.close)
        self.patches.enter_context(patch.dict(os.environ, {"ELECTRO_DEV_SERIAL_TEST": "1"}))
        self.patches.enter_context(patch.object(sys, "frozen", False, create=True))
        self.patches.enter_context(patch.object(runner.config, "PACKAGED", False))
        self.patches.enter_context(patch.object(runner.config, "ENGINE_TOKEN", "isolated-test-token"))
        self.patches.enter_context(patch.object(runner.config, "ELECTRO_HOME", runner.DEV_HOME))
        self.patches.enter_context(patch.object(runner.licensing, "hardware_fingerprint", return_value="a" * 64))
        self.original_state = {"valid": False, "source": "none", "info": {}}
        self.original_current = self.patches.enter_context(
            patch.object(runner.licensing, "current_state", side_effect=lambda: {
                **self.original_state, "info": dict(self.original_state["info"])
            })
        )
        self.session = runner.DevSerialSession()
        self.addCleanup(self.session.restore)

    def test_install_requires_every_isolation_guard(self):
        self.assertTrue(runner.dev_serial_allowed())
        invalid_guards = (
            patch.object(sys, "frozen", True),
            patch.object(runner.config, "PACKAGED", True),
            patch.dict(os.environ, {"ELECTRO_DEV_SERIAL_TEST": "0"}),
            patch.object(runner.config, "ENGINE_TOKEN", ""),
            patch.object(runner.config, "ELECTRO_HOME", runner.ROOT / "customer-data"),
        )
        for guard in invalid_guards:
            with self.subTest(guard=guard.attribute if hasattr(guard, "attribute") else "environment"):
                with guard:
                    self.assertFalse(runner.dev_serial_allowed())
                    with self.assertRaises(runner.licensing.LicenseError):
                        self.session.install()
                    self.assertIs(runner.licensing.current_state, self.original_current)

    def test_only_normalized_exact_serial_is_accepted(self):
        self.session.install()
        for key in ("ELECTRO123456789", " electro-123-456-789 \n", "electro 123456789"):
            with self.subTest(key=key):
                self.assertTrue(self.session.activate(key)["valid"])
                self.session.deactivate()
        for key in ("", None, "ELECTRO123456788", "XELECTRO123456789", "ELECTRO123456789X", "ELECTRO_123456789"):
            with self.subTest(key=key):
                with self.assertRaises(runner.licensing.LicenseError):
                    self.session.activate(key)
                self.assertFalse(runner.licensing.is_licensed())

    def test_installed_session_drives_existing_license_helpers_and_deactivates(self):
        self.session.install()
        self.assertFalse(runner.licensing.is_licensed())
        activated = runner.licensing.activate(runner.DEV_SERIAL)
        self.assertEqual(activated["source"], "dev_test")
        self.assertTrue(runner.licensing.is_licensed())
        public = runner.licensing.serialized_state()
        self.assertTrue(public["has_activation"])
        self.assertFalse(public["needs_verification"])
        self.assertEqual(public["last_license_verified_app_version"], runner.config.APP_VERSION)
        self.assertNotIn(runner.DEV_SERIAL, str(public))
        self.assertTrue(runner.licensing.revalidate()["valid"])
        self.assertFalse(runner.licensing.deactivate()["valid"])
        self.assertFalse(runner.licensing.is_licensed())
        self.assertEqual(self.original_state, {"valid": False, "source": "none", "info": {}})

    def test_returned_snapshots_cannot_mutate_session(self):
        self.session.install()
        state = self.session.activate(runner.DEV_SERIAL)
        state["valid"] = False
        state["info"]["has_activation"] = False
        current = self.session.current_state()
        self.assertTrue(current["valid"])
        self.assertTrue(current["info"]["has_activation"])

    def test_revalidation_does_not_extend_the_process_session_deadline(self):
        self.session.install()
        with patch.object(runner.time, "monotonic", return_value=100):
            initial = self.session.activate(runner.DEV_SERIAL)
        deadline = initial["info"]["session_deadline"]
        with patch.object(runner.time, "monotonic", return_value=deadline - 1):
            state = self.session.revalidate()
            self.assertTrue(state["valid"])
            self.assertEqual(state["info"]["session_deadline"], deadline)
        with patch.object(runner.time, "monotonic", return_value=deadline):
            self.assertFalse(runner.licensing.is_licensed())
            expired = self.session.revalidate()
            self.assertFalse(expired["valid"])
            self.assertTrue(expired["info"]["needs_verification"])

    def test_changed_guards_drop_prior_test_activation_permanently(self):
        changed_guards = (
            patch.object(sys, "frozen", True),
            patch.object(runner.config, "PACKAGED", True),
            patch.dict(os.environ, {"ELECTRO_DEV_SERIAL_TEST": ""}),
            patch.object(runner.config, "ENGINE_TOKEN", ""),
            patch.object(runner.config, "ELECTRO_HOME", runner.ROOT / "customer-data"),
        )
        self.session.install()
        for guard in changed_guards:
            with self.subTest(guard=guard.attribute if hasattr(guard, "attribute") else "environment"):
                self.session.activate(runner.DEV_SERIAL)
                with guard:
                    self.assertFalse(runner.licensing.is_licensed())
                    self.assertFalse(self.session.revalidate()["valid"])
                    with self.assertRaises(runner.licensing.LicenseError):
                        self.session.activate(runner.DEV_SERIAL)
                self.assertFalse(self.session.current_state()["valid"])

    def test_activation_lifecycle_never_reads_or_writes_license_vault_or_network(self):
        (ROOT / "build").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="dev-serial-tests-", dir=ROOT / "build") as directory:
            vault = Path(directory) / ".license_vault"
            sentinel = b"existing customer vault must remain untouched"
            vault.write_bytes(sentinel)
            with ExitStack() as patches:
                patches.enter_context(patch.object(runner.config, "LICENSE_VAULT_PATH", vault))
                forbidden = [patches.enter_context(patch.object(target, name, side_effect=AssertionError("Forbidden licensing I/O")))
                             for target, name in ((runner.licensing.security, "load_vault"),
                                                  (runner.licensing.security, "save_vault"),
                                                  (runner.licensing, "_request"),
                                                  (runner.licensing.httpx, "post"),
                                                  (runner.licensing, "_clear_vault"))]
                self.session.install()
                self.session.activate(runner.DEV_SERIAL)
                self.session.current_state()
                self.session.revalidate()
                self.session.deactivate()
                for mocked in forbidden:
                    mocked.assert_not_called()
            self.assertEqual(vault.read_bytes(), sentinel)
            self.assertEqual(list(Path(directory).iterdir()), [vault])

    def test_restore_returns_all_production_entry_points_and_new_session_has_no_activation(self):
        original = {name: getattr(runner.licensing, name)
                    for name in ("current_state", "activate", "revalidate", "deactivate")}
        self.session.install()
        self.session.activate(runner.DEV_SERIAL)
        self.session.restore()
        for name, value in original.items():
            self.assertIs(getattr(runner.licensing, name), value)
        other_process_session = runner.DevSerialSession()
        self.assertFalse(other_process_session.current_state()["valid"])


if __name__ == "__main__":
    unittest.main()
