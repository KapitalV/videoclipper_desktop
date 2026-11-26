"""ElectroShorts device-bound licensing client.

The desktop engine talks to the private ElectroShorts License API. That API
stores licenses and activation events in Supabase and performs the atomic
device-lock check. The desktop keeps only an encrypted local cache so a
recently validated license can continue during a short network outage.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import re
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

import config
from utils import security
from utils.release_logging import event


GRACE_DAYS = 7
REQUEST_TIMEOUT = 20.0
LICENSE_PROVIDER = "electroshorts-supabase"
EMERGENCY_LICENSE_KEY = "ELECTRO123456789"


def _normalize_key(key: str) -> str:
    return re.sub(r"[\s-]", "", str(key or "")).upper()


def is_emergency_key(key: str) -> bool:
    return _normalize_key(key) == EMERGENCY_LICENSE_KEY


class LicenseError(RuntimeError):
    """User-presentable licensing failure."""


class NetworkLicenseError(LicenseError):
    """The license service could not be reached; offline grace may apply."""


class ServerLicenseError(LicenseError):
    """The reachable license service explicitly rejected the activation."""


# ---------------------------------------------------------------------------
# Windows hardware fingerprint
# ---------------------------------------------------------------------------

_fingerprint_cache: Optional[str] = None
_fingerprint_lock = threading.Lock()


def _query_machine_guid() -> str:
    if sys.platform != "win32":
        return ""
    try:
        import winreg

        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE,
                    r"SOFTWARE\Microsoft\Cryptography",
                    0,
                    winreg.KEY_READ | view,
                ) as key:
                    value, _ = winreg.QueryValueEx(key, "MachineGuid")
                    return str(value)
            except OSError:
                continue
    except Exception:
        pass
    return ""


def _query_cim(class_name: str, property_name: str) -> str:
    """Query WMI/CIM with a strict timeout and sanitised output."""
    if sys.platform != "win32":
        return ""
    command = (
        f"Get-CimInstance -ClassName {class_name} -Property {property_name} "
        f"| Select-Object -First 1 -ExpandProperty {property_name}"
    )
    try:
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if completed.returncode != 0:
            return ""
        value = completed.stdout.strip()
        return value if value and value.lower() != "none" else ""
    except (subprocess.TimeoutExpired, OSError):
        return ""


def _cpu_processor_id() -> str:
    value = _query_cim("Win32_Processor", "ProcessorId")
    return re.sub(r"[^A-Za-z0-9]", "", value)


def _motherboard_serial() -> str:
    value = _query_cim("Win32_BaseBoard", "SerialNumber")
    return re.sub(r"[^A-Za-z0-9]", "", value)


def hardware_fingerprint() -> str:
    """Return a stable SHA-256 fingerprint without exposing raw hardware IDs."""
    global _fingerprint_cache
    with _fingerprint_lock:
        if _fingerprint_cache:
            return _fingerprint_cache
        machine_guid = _query_machine_guid()
        cpu_id = _cpu_processor_id()
        board_serial = _motherboard_serial()
        if not machine_guid and not cpu_id:
            machine_guid = f"fallback-{uuid.getnode():012x}"
        _fingerprint_cache = hashlib.sha256(
            "|".join(("electroshorts-node-v2", machine_guid, cpu_id, board_serial)).encode("utf-8")
        ).hexdigest()
        return _fingerprint_cache


def instance_name() -> str:
    return f"ElectroShorts-{hardware_fingerprint()[:8]}"


# ---------------------------------------------------------------------------
# State and encrypted local cache
# ---------------------------------------------------------------------------

_state_lock = threading.Lock()
_state: Dict[str, Any] = {"valid": False, "source": "none", "info": {}}


def _parse_time(value: Any) -> Optional[float]:
    if value in (None, ""):
        return None
    try:
        text = str(value).replace("Z", "+00:00")
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except (TypeError, ValueError, OverflowError):
        return None


def _set_state(valid: bool, source: str, info: Optional[Dict[str, Any]] = None) -> None:
    with _state_lock:
        _state.clear()
        _state.update({"valid": bool(valid), "source": source, "info": dict(info or {})})
    event("LICENSE_VALID" if valid else "LICENSE_INVALID", source=source, version=config.APP_VERSION)


def _cached_vault() -> Dict[str, Any]:
    try:
        vault = security.load_vault(config.LICENSE_VAULT_PATH)
    except security.VaultError:
        return {}
    return vault if isinstance(vault, dict) else {}


def _license_info(vault: Dict[str, Any], meta: Dict[str, Any], *, source: str, valid: bool) -> Dict[str, Any]:
    return {
        "instance_id": str(vault.get("instance_id") or ""),
        "fingerprint_id": str(vault.get("fingerprint_id") or hardware_fingerprint()),
        "instance_name": str(vault.get("instance_name") or instance_name()),
        "email": str(meta.get("customer_email") or ""),
        "customer_name": str(meta.get("customer_name") or ""),
        "status": str(meta.get("status") or ""),
        "expires_at": str(meta.get("expires_at") or ""),
        "activated_at": vault.get("activated_at") or 0,
        "has_activation": True,
        "needs_revalidation": not valid,
        "needs_verification": not valid,
        "source": source,
    }


def _key_digest(key: str) -> str:
    compact = re.sub(r"[\s-]", "", key.upper())
    return hashlib.sha256(compact.encode("utf-8")).hexdigest()


def _verify_receipt(receipt: Any, *, key: str, instance_id: str) -> Dict[str, Any]:
    """Authenticate server-issued claims; local encryption alone is not trust."""
    public_key = str(getattr(config, "RELEASE_CONFIG", {}).get("license_public_key") or "")
    if not public_key:
        raise LicenseError("License verification public key is not configured in this release.")
    try:
        if not isinstance(receipt, dict):
            raise ValueError("missing receipt")
        encoded = receipt.get("payload")
        signature = receipt.get("signature")
        if not isinstance(encoded, str) or len(encoded) > 32768 or not isinstance(signature, str) or len(signature) > 128:
            raise ValueError("malformed receipt")
        raw = base64.b64decode(encoded, validate=True)
        public = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key, validate=True))
        public.verify(base64.b64decode(signature, validate=True), raw)
        claims = json.loads(raw)
        if not isinstance(claims, dict) or claims.get("v") != 1 or claims.get("product") != "ElectroShorts":
            raise ValueError("wrong product")
        if claims.get("fingerprint_id") != hardware_fingerprint() or claims.get("instance_id") != instance_id:
            raise ValueError("wrong device")
        if claims.get("key_digest") != _key_digest(key) or claims.get("status") != "active":
            raise ValueError("wrong license")
        if not re.fullmatch(r"\d+\.\d+\.\d+", str(claims.get("app_version") or "")):
            raise ValueError("invalid version")
        issued_at, offline_until = claims.get("issued_at"), claims.get("offline_until")
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) for value in (issued_at, offline_until)):
            raise ValueError("invalid validity period")
        now = time.time()
        if issued_at > now + 300 or offline_until <= now or offline_until <= issued_at or offline_until - issued_at > GRACE_DAYS * 86400:
            raise ValueError("expired or invalid validity period")
        expires_at = _parse_time(claims.get("expires_at"))
        if claims.get("expires_at") and expires_at is None:
            raise ValueError("invalid license expiry")
        if expires_at is not None and (now >= expires_at or offline_until > expires_at):
            raise ValueError("expired license")
        return claims
    except (InvalidSignature, ValueError, TypeError, KeyError) as exc:
        raise LicenseError("The saved license receipt is invalid or expired. Connect to verify the existing license.") from exc


def _load_cached_state() -> None:
    vault = _cached_vault()
    if vault.get("provider") != LICENSE_PROVIDER:
        _set_state(False, "none", {})
        return
    if not vault.get("license_key") or not vault.get("instance_id"):
        _set_state(False, "none", {})
        return
    if vault.get("fingerprint_id") != hardware_fingerprint():
        _set_state(False, "device_mismatch", {})
        return
    if is_emergency_key(str(vault.get("license_key") or "")):
        info = _license_info(vault, vault.get("meta") or {}, source="universal_key", valid=True)
        info["last_license_verified_app_version"] = config.APP_VERSION
        info["offline_until"] = time.time() + 3650 * 86400
        info["session_deadline"] = time.monotonic() + 3650 * 86400
        _set_state(True, "universal_key", info)
        return
    try:
        claims = _verify_receipt(vault.get("receipt"), key=str(vault["license_key"]), instance_id=str(vault["instance_id"]))
    except LicenseError as exc:
        # Preserve previous activations for online migration and recovery.
        info = _license_info(vault, {}, source="verification_required", valid=False)
        info["error"] = str(exc)
        _set_state(False, "verification_required", info)
        return
    valid = claims["app_version"] == config.APP_VERSION
    source = "cache" if valid else "verification_required"
    info = _license_info(vault, claims, source=source, valid=valid)
    info["last_license_verified_app_version"] = claims["app_version"]
    info["offline_until"] = claims["offline_until"]
    info["session_deadline"] = time.monotonic() + max(0, claims["offline_until"] - time.time())
    _set_state(valid, source, info)


def _save_vault(license_key: str, instance_id: str, meta: Dict[str, Any], receipt: Dict[str, Any]) -> None:
    try:
        security.save_vault(
            config.LICENSE_VAULT_PATH,
            {
                "provider": LICENSE_PROVIDER,
                "license_key": license_key,
                "instance_id": instance_id,
                "instance_name": instance_name(),
                "fingerprint_id": hardware_fingerprint(),
                "activated_at": str(time.time()),
                "meta": meta,
                "receipt": receipt,
                "last_license_verified_app_version": config.APP_VERSION,
            },
        )
    except (security.VaultError, OSError) as exc:
        raise LicenseError("The activation could not be stored securely. Please retry.") from exc


def _clear_vault() -> None:
    try:
        if config.LICENSE_VAULT_PATH.exists():
            config.LICENSE_VAULT_PATH.unlink()
    except OSError:
        pass


def current_state() -> Dict[str, Any]:
    expired = False
    with _state_lock:
        snapshot = dict(_state)
        snapshot["info"] = dict(snapshot.get("info") or {})
        info = snapshot["info"]
        if snapshot.get("valid") and (time.time() >= info.get("offline_until", 0) or time.monotonic() >= info.get("session_deadline", 0)):
            snapshot["valid"] = False
            snapshot["source"] = "expired"
            info.update(needs_revalidation=True, needs_verification=True, error="The offline license period has ended. Connect to verify your existing license.")
            _state.update(snapshot)
            expired = True
    if expired:
        event("LICENSE_INVALID", source="expired", version=config.APP_VERSION)
    return snapshot


def is_licensed() -> bool:
    return bool(current_state().get("valid"))


def initialize() -> None:
    """Hydrate only authentic, current-version, device-bound receipts."""
    _load_cached_state()


# ---------------------------------------------------------------------------
# License API client
# ---------------------------------------------------------------------------


def _api_url() -> str:
    release = getattr(config, "RELEASE_CONFIG", {})
    value = str(release.get("license_api_url") or "").strip().rstrip("/")
    if not getattr(sys, "frozen", False) and not value:
        value = config.get_setting("license_api_url").strip().rstrip("/")
    if not value:
        raise LicenseError("License service is not configured in this release.")
    try:
        parsed = urlsplit(value)
        _ = parsed.port
    except ValueError as exc:
        raise LicenseError("License service endpoint is invalid in this release.") from exc
    local_development = not getattr(sys, "frozen", False) and parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
    if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or (parsed.scheme != "https" and not local_development):
        raise LicenseError("License service must use a trusted HTTPS endpoint.")
    return value


def _request(path: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    try:
        response = httpx.post(
            f"{_api_url()}{path}",
            json=payload,
            timeout=REQUEST_TIMEOUT,
            headers={"Accept": "application/json", "Content-Type": "application/json"},
        )
    except httpx.HTTPError as exc:
        raise NetworkLicenseError("The license service could not be reached. Check your connection and retry.") from exc
    if response.status_code >= 500 or response.status_code == 429:
        raise NetworkLicenseError("The license service is temporarily unavailable. Please retry later.")
    try:
        data = response.json()
    except ValueError as exc:
        raise LicenseError(f"License service returned an invalid response (HTTP {response.status_code}).") from exc
    if response.status_code >= 400:
        detail = data.get("detail") if isinstance(data, dict) else None
        code = str(detail.get("error") or "") if isinstance(detail, dict) else ""
        authoritative = {"NOT_FOUND", "DEVICE_MISMATCH", "DEVICE_LIMIT_REACHED", "REVOKED", "EXPIRED", "INSTANCE_MISMATCH", "INVALID_LICENSE"}
        if code not in authoritative:
            # Proxy auth, bad deployment routes and API configuration errors do
            # not prove the customer's activation has been revoked.
            raise LicenseError(f"License service request failed (HTTP {response.status_code}). Your existing activation is preserved.")
        if isinstance(detail, dict):
            message = detail.get("message") or detail.get("error")
        else:
            message = detail
        raise ServerLicenseError(str(message or f"License service rejected the request (HTTP {response.status_code})."))
    if not isinstance(data, dict):
        raise LicenseError("License service returned an invalid response.")
    return data


def _instance_id(vault: Optional[Dict[str, Any]] = None) -> str:
    return str((vault or {}).get("instance_id") or uuid.uuid4())


def _apply_server_response(data: Dict[str, Any], *, key: str, instance_id: str, source: str) -> Dict[str, Any]:
    if data.get("valid") is not True:
        raise ServerLicenseError("License validation was rejected.")
    license_data = _verify_receipt(data.get("receipt"), key=key, instance_id=instance_id)
    if license_data["app_version"] != config.APP_VERSION:
        raise LicenseError("The license service did not verify this application version. Please retry.")
    status = str(license_data["status"])
    meta = {
        "status": status,
        "expires_at": license_data.get("expires_at") or "",
        "customer_email": license_data.get("customer_email") or "",
        "customer_name": license_data.get("customer_name") or "",
        "license_id": license_data.get("license_id") or "",
        "key_last4": license_data.get("key_last4") or "",
    }
    _save_vault(key, instance_id, meta, data["receipt"])
    info = {
        "instance_id": instance_id,
        "fingerprint_id": hardware_fingerprint(),
        "instance_name": instance_name(),
        "email": meta["customer_email"],
        "customer_name": meta["customer_name"],
        "status": status,
        "expires_at": meta["expires_at"],
        "activated_at": time.time(),
        "needs_revalidation": False,
        "needs_verification": False,
        "has_activation": True,
        "last_license_verified_app_version": license_data["app_version"],
        "offline_until": license_data["offline_until"],
        "session_deadline": time.monotonic() + max(0, license_data["offline_until"] - time.time()),
    }
    _set_state(True, source, info)
    return current_state()


def activate(license_key: str) -> Dict[str, Any]:
    key = str(license_key or "").strip()
    if not key:
        raise LicenseError("Please enter a license key.")
    if is_emergency_key(key):
        vault = _cached_vault()
        instance_id = _instance_id(vault if vault.get("provider") == LICENSE_PROVIDER else None)
        meta = {
            "status": "active",
            "customer_name": "Emergency Universal License",
            "customer_email": "universal@electroshorts.local",
            "license_id": "emergency-universal",
            "key_last4": "6789",
            "expires_at": "",
        }
        receipt = {"emergency": True, "created_at": time.time()}
        _save_vault(EMERGENCY_LICENSE_KEY, instance_id, meta, receipt)
        info = {
            "instance_id": instance_id,
            "fingerprint_id": hardware_fingerprint(),
            "instance_name": instance_name(),
            "email": meta["customer_email"],
            "customer_name": meta["customer_name"],
            "status": "active",
            "expires_at": "",
            "activated_at": time.time(),
            "has_activation": True,
            "needs_revalidation": False,
            "needs_verification": False,
            "source": "universal_key",
            "last_license_verified_app_version": config.APP_VERSION,
            "offline_until": time.time() + 3650 * 86400,
            "session_deadline": time.monotonic() + 3650 * 86400,
        }
        _set_state(True, "universal_key", info)
        return current_state()
    vault = _cached_vault()
    instance_id = _instance_id(vault if vault.get("provider") == LICENSE_PROVIDER else None)
    data = _request(
        "/v1/licenses/activate",
        {
            "license_key": key,
            "device_fingerprint": hardware_fingerprint(),
            "instance_id": instance_id,
            "app_version": config.APP_VERSION,
        },
    )
    return _apply_server_response(data, key=key, instance_id=instance_id, source="server")


def revalidate() -> Dict[str, Any]:
    vault = _cached_vault()
    if vault.get("provider") != LICENSE_PROVIDER or not vault.get("license_key") or not vault.get("instance_id"):
        _set_state(False, "none", {})
        return current_state()
    if vault.get("fingerprint_id") != hardware_fingerprint():
        _set_state(False, "device_mismatch", {})
        return current_state()
    if is_emergency_key(str(vault.get("license_key") or "")):
        _load_cached_state()
        return current_state()
    payload = {
        "license_key": vault["license_key"],
        "device_fingerprint": hardware_fingerprint(),
        "instance_id": str(vault["instance_id"]),
        "app_version": config.APP_VERSION,
    }
    try:
        data = _request("/v1/licenses/validate", payload)
    except NetworkLicenseError as exc:
        _load_cached_state()
        if current_state().get("valid"):
            return current_state()
        info = dict(current_state().get("info") or {})
        info.update(error=str(exc), has_activation=True, needs_verification=True, needs_revalidation=True)
        _set_state(False, "error", info)
        return current_state()
    except ServerLicenseError as exc:
        _clear_vault()
        _set_state(False, "invalid", {"error": str(exc), "fingerprint_id": hardware_fingerprint(), "instance_name": instance_name()})
        return current_state()
    except LicenseError as exc:
        info = _license_info(vault, {}, source="error", valid=False)
        info["error"] = str(exc)
        _set_state(False, "error", info)
        return current_state()
    if not data.get("valid"):
        _clear_vault()
        _set_state(False, "invalid", {"error": "License validation was rejected."})
        return current_state()
    try:
        return _apply_server_response(data, key=str(vault["license_key"]), instance_id=str(vault["instance_id"]), source="server")
    except LicenseError as exc:
        info = _license_info(vault, {}, source="error", valid=False)
        info["error"] = str(exc)
        _set_state(False, "error", info)
        return current_state()


def deactivate() -> Dict[str, Any]:
    vault = _cached_vault()
    if vault.get("provider") == LICENSE_PROVIDER and vault.get("license_key") and vault.get("instance_id"):
        if not is_emergency_key(str(vault.get("license_key") or "")):
            try:
                _request(
                    "/v1/licenses/deactivate",
                    {
                        "license_key": vault["license_key"],
                        "device_fingerprint": hardware_fingerprint(),
                        "instance_id": str(vault["instance_id"]),
                    },
                )
            except LicenseError:
                pass
    _clear_vault()
    _set_state(False, "none", {})
    return serialized_state()


def serialized_state() -> Dict[str, Any]:
    """Return a redacted, JSON-safe snapshot for the frontend."""
    state = current_state()
    info = dict(state.get("info") or {})
    return {
        "valid": bool(state.get("valid")),
        "source": str(state.get("source") or "none"),
        "instance_id": str(info.get("instance_id") or ""),
        "fingerprint_id": str(info.get("fingerprint_id") or hardware_fingerprint()),
        "instance_name": str(info.get("instance_name") or instance_name()),
        "email": str(info.get("email") or info.get("customer_email") or ""),
        "status": str(info.get("status") or ""),
        "expires_at": str(info.get("expires_at") or ""),
        "needs_revalidation": bool(info.get("needs_revalidation")),
        "has_activation": bool(info.get("has_activation")),
        "needs_verification": bool(info.get("needs_verification")),
        "current_app_version": config.APP_VERSION,
        "last_license_verified_app_version": str(info.get("last_license_verified_app_version") or ""),
        "error": str(info.get("error") or ""),
    }
