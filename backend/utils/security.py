"""Local credential protection for ElectroShorts.

Primary path on Windows: DPAPI (CryptProtectData / CryptUnprotectData) which
binds ciphertext to the current user + machine. Windows fails closed if DPAPI
is unavailable. Non-Windows development uses AES-GCM; it is not a license trust
anchor, and licenses must additionally carry the server's signature.

Vault file format (JSON):
    {"v": 1, "alg": "dpapi" | "aes-gcm", "payload": "<base64>", "nonce": "..."}
"""
from __future__ import annotations

import base64
import ctypes
import json
import os
import platform
import sys
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any, Dict

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives import hashes

VAULT_VERSION = 1
_SALT = b"ElectroShortsvault-salt-v1"
_vault_io_lock = threading.Lock()

try:  # Windows-only plumbing
    import ctypes.wintypes as wintypes

    class _DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]

    if sys.platform == "win32":
        _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _crypt32.CryptProtectData.argtypes = [ctypes.POINTER(_DATA_BLOB), wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DATA_BLOB)]
        _crypt32.CryptProtectData.restype = wintypes.BOOL
        _crypt32.CryptUnprotectData.argtypes = [ctypes.POINTER(_DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DATA_BLOB)]
        _crypt32.CryptUnprotectData.restype = wintypes.BOOL
        _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        _kernel32.LocalFree.restype = ctypes.c_void_p
        _HAS_DPAPI = True
    else:
        _HAS_DPAPI = False
except (ImportError, AttributeError, OSError):  # non-Windows
    _HAS_DPAPI = False


class VaultError(RuntimeError):
    """Raised when a vault file is missing, corrupt or fails authentication."""


# ---------------------------------------------------------------------------
# Machine binding material
# ---------------------------------------------------------------------------


def _machine_guid() -> str:
    if sys.platform == "win32":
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
    # Non-Windows dev fallback.
    return f"{platform.node()}|{platform.system()}|{uuid.getnode()}"


def _derive_key() -> bytes:
    material = _machine_guid().encode("utf-8") or b"electroshorts-fallback"
    hkdf = HKDF(algorithm=hashes.SHA256(), length=32, salt=_SALT, info=b"electroshorts/aes-vault")
    return hkdf.derive(material)


# ---------------------------------------------------------------------------
# DPAPI
# ---------------------------------------------------------------------------


def _blob(data: bytes) -> _DATA_BLOB:
    buf = ctypes.create_string_buffer(data, len(data))
    result = _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    result._buffer = buf  # Keep the input alive for the entire native call.
    return result


def _dpapi_protect(data: bytes) -> bytes:
    src = _blob(data)
    dst = _DATA_BLOB()
    description = ctypes.c_wchar_p("ElectroShorts secret")
    if not _crypt32.CryptProtectData(
        ctypes.byref(src), description, None, None, None, 1, ctypes.byref(dst)
    ):
        raise VaultError("CryptProtectData failed (winerror=%s)" % ctypes.get_last_error())
    try:
        return ctypes.string_at(dst.pbData, dst.cbData)
    finally:
        _kernel32.LocalFree(dst.pbData)


def _dpapi_unprotect(data: bytes) -> bytes:
    src = _blob(data)
    dst = _DATA_BLOB()
    if not _crypt32.CryptUnprotectData(
        ctypes.byref(src), None, None, None, None, 1, ctypes.byref(dst)
    ):
        raise VaultError("CryptUnprotectData failed (wrong user/machine or tampering)")
    try:
        return ctypes.string_at(dst.pbData, dst.cbData)
    finally:
        _kernel32.LocalFree(dst.pbData)


# ---------------------------------------------------------------------------
# Generic encrypt/decrypt with automatic strategy selection
# ---------------------------------------------------------------------------


def encrypt_bytes(data: bytes) -> Dict[str, str]:
    if sys.platform == "win32":
        if not _HAS_DPAPI:
            raise VaultError("Windows DPAPI is unavailable; credentials cannot be stored securely")
        payload = _dpapi_protect(data)
        return {"alg": "dpapi", "payload": base64.b64encode(payload).decode("ascii")}
    key = _derive_key()
    nonce = os.urandom(12)
    ct = AESGCM(key).encrypt(nonce, data, b"electroshorts-vault")
    return {
        "alg": "aes-gcm",
        "payload": base64.b64encode(ct).decode("ascii"),
        "nonce": base64.b64encode(nonce).decode("ascii"),
    }


def decrypt_bytes(envelope: Dict[str, str]) -> bytes:
    alg = envelope.get("alg")
    try:
        payload = base64.b64decode(envelope["payload"], validate=True)
    except (KeyError, ValueError) as exc:
        raise VaultError("Malformed vault payload") from exc
    if alg == "dpapi":
        if not (_HAS_DPAPI and sys.platform == "win32"):
            raise VaultError("DPAPI vault cannot be opened on this machine")
        return _dpapi_unprotect(payload)
    if alg == "aes-gcm":
        if sys.platform == "win32":
            raise VaultError("Windows requires a DPAPI vault; legacy AES vault is not trusted")
        try:
            nonce = base64.b64decode(envelope["nonce"], validate=True)
            return AESGCM(_derive_key()).decrypt(nonce, payload, b"electroshorts-vault")
        except Exception as exc:
            raise VaultError("AES-GCM authentication failed") from exc
    raise VaultError(f"Unknown vault algorithm: {alg!r}")


# ---------------------------------------------------------------------------
# Vault file persistence
# ---------------------------------------------------------------------------


def _save_vault(path: Path, values: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    envelope = encrypt_bytes(json.dumps(values, ensure_ascii=False).encode("utf-8"))
    envelope["v"] = VAULT_VERSION
    # Unique files prevent overlapping saves from replacing each other's data.
    descriptor, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    tmp = Path(temporary)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(envelope, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    except OSError as exc:
        raise VaultError("Could not persist the encrypted vault") from exc
    finally:
        tmp.unlink(missing_ok=True)


def _load_vault(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        envelope = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(envelope, dict) or envelope.get("v") != VAULT_VERSION:
            raise VaultError("Unsupported vault format")
        raw = decrypt_bytes(envelope)
        values = json.loads(raw.decode("utf-8"))
        if not isinstance(values, dict):
            raise VaultError("Vault root is not an object")
        return {str(k): v for k, v in values.items()}
    except VaultError:
        raise
    except Exception as exc:
        raise VaultError(f"Vault file is corrupt: {exc}") from exc


def save_vault(path: Path, values: Dict[str, Any]) -> None:
    # Windows sharing semantics can reject replacement during another write.
    with _vault_io_lock:
        _save_vault(path, values)


def load_vault(path: Path) -> Dict[str, Any]:
    with _vault_io_lock:
        return _load_vault(path)
