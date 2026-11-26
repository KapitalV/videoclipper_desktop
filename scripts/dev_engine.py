"""Isolated source-engine launcher for the explicitly enabled test serial.

This script is outside the packaged backend and never writes an activation
vault or contacts the private license API. Activation lasts for this process.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import sys
import threading
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import config
from services import licensing_service as licensing

DEV_SERIAL = "ELECTRO123456789"
DEV_HOME = ROOT / "build" / "dev-network" / "engine-data"


def dev_serial_allowed() -> bool:
    return (
        not getattr(sys, "frozen", False)
        and not config.PACKAGED
        and os.environ.get("ELECTRO_DEV_SERIAL_TEST") == "1"
        and bool(config.ENGINE_TOKEN)
        and config.ELECTRO_HOME.resolve() == DEV_HOME.resolve()
    )


class DevSerialSession:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: dict[str, Any] | None = None
        self._original = {name: getattr(licensing, name) for name in
                          ("current_state", "activate", "revalidate", "deactivate")}

    def install(self) -> None:
        if not dev_serial_allowed():
            raise licensing.LicenseError("The development serial requires the isolated source test launcher.")
        for name in self._original:
            setattr(licensing, name, getattr(self, name))

    def restore(self) -> None:
        for name, original in self._original.items():
            setattr(licensing, name, original)

    def current_state(self) -> dict[str, Any]:
        with self._lock:
            if not dev_serial_allowed():
                self._state = None
            if self._state is not None:
                state = {**self._state, "info": dict(self._state["info"])}
                if time.monotonic() >= state["info"]["session_deadline"]:
                    state["valid"] = False
                    state["info"].update(needs_revalidation=True, needs_verification=True)
                return state
        return self._original["current_state"]()

    def activate(self, license_key: str) -> dict[str, Any]:
        if not dev_serial_allowed():
            raise licensing.LicenseError("The development serial is disabled.")
        normalized = re.sub(r"[\s-]", "", str(license_key or "").upper())
        if normalized != DEV_SERIAL:
            raise licensing.LicenseError("Invalid development serial key.")
        now = time.time()
        with self._lock:
            self._state = {
                "valid": True, "source": "dev_test",
                "info": {
                    "instance_id": "development-session",
                    "fingerprint_id": licensing.hardware_fingerprint(),
                    "instance_name": "Development test",
                    "status": "active", "has_activation": True,
                    "needs_revalidation": False, "needs_verification": False,
                    "last_license_verified_app_version": config.APP_VERSION,
                    "activated_at": now, "offline_until": now + 86400,
                    "session_deadline": time.monotonic() + 86400,
                },
            }
        return self.current_state()

    def revalidate(self) -> dict[str, Any]:
        return self.current_state()

    def deactivate(self) -> dict[str, Any]:
        with self._lock:
            self._state = None
        return licensing.serialized_state()


def main() -> None:
    session = DevSerialSession()
    session.install()
    import app
    app.main()


if __name__ == "__main__":
    main()
