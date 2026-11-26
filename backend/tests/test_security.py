from __future__ import annotations

import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
from utils import security


class VaultSecurityTests(unittest.TestCase):
    def test_windows_fails_closed_without_dpapi(self):
        with patch.object(security.sys, "platform", "win32"), patch.object(security, "_HAS_DPAPI", False):
            with self.assertRaises(security.VaultError):
                security.encrypt_bytes(b"private-key")

    def test_windows_never_decrypts_weak_legacy_aes_vault(self):
        with patch.object(security.sys, "platform", "linux"):
            envelope = security.encrypt_bytes(b"private-key")
        with patch.object(security.sys, "platform", "win32"):
            with self.assertRaises(security.VaultError):
                security.decrypt_bytes(envelope)

    def test_real_roundtrip_tampering_and_concurrent_atomic_saves(self):
        # On Windows this exercises CryptProtectData/CryptUnprotectData and the
        # 64-bit LocalFree prototypes, not a mock of native encryption.
        (BACKEND.parent / "build").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="vault-tests-", dir=BACKEND.parent / "build") as folder:
            target = Path(folder) / ".vault"
            values = [{"private": "secret-" + str(index), "nested": {"index": index}} for index in range(20)]
            with ThreadPoolExecutor(max_workers=4) as executor:
                list(executor.map(lambda value: security.save_vault(target, value), values))
            self.assertIn(security.load_vault(target), values)
            self.assertEqual(list(Path(folder).glob("*.tmp")), [])
            self.assertNotIn("secret-", target.read_text())
            import json
            envelope = json.loads(target.read_text())
            envelope["payload"] = "dGFtcGVyZWQ="
            target.write_text(json.dumps(envelope))
            with self.assertRaises(security.VaultError):
                security.load_vault(target)


if __name__ == "__main__":
    unittest.main()
