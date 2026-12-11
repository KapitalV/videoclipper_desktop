"""ElectroShorts engine configuration.

Resolves all runtime paths (portable %APPDATA% layout), encrypted settings
vault access and API-key resolution for the packaged PyInstaller sidecar.
"""
from __future__ import annotations

import os
import json
import sys
import threading
from pathlib import Path
from typing import Any, Dict, Optional

APP_NAME = "ElectroShorts"
from version import APP_VERSION
ENGINE_ID = "electro-engine"

# Public trust configuration is shipped with the engine. Never read license or
# update trust roots from the editable settings vault in production.
_release_config_path = Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "release-config.json"
try:
    RELEASE_CONFIG = json.loads(_release_config_path.read_text(encoding="utf-8"))
    if not isinstance(RELEASE_CONFIG, dict):
        raise ValueError("Release configuration must be an object")
except (OSError, ValueError):
    RELEASE_CONFIG = {}
ENGINE_TOKEN = os.environ.get("ELECTRO_ENGINE_TOKEN", "")
PACKAGED = bool(getattr(sys, "frozen", False))

# ---------------------------------------------------------------------------
# Portable storage layout: %APPDATA%/ElectroShorts on Windows, ~/.electroshorts
# elsewhere (developer machines / CI). ELECTRO_HOME overrides everything.
# ---------------------------------------------------------------------------


def _default_home() -> Path:
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / APP_NAME
    return Path.home() / f".{APP_NAME.lower()}"


ELECTRO_HOME = Path(os.environ.get("ELECTRO_HOME") or _default_home())

# Keep license, settings and existing project references in their original
# roaming location; large transient artifacts belong in LocalAppData. Explicit
# isolated ELECTRO_HOME paths (tests/portable source runs) stay self-contained.
RUNTIME_HOME = ELECTRO_HOME
if sys.platform == "win32" and ELECTRO_HOME == _default_home() and os.environ.get("LOCALAPPDATA"):
    RUNTIME_HOME = Path(os.environ["LOCALAPPDATA"]) / APP_NAME

WORK_DIR = RUNTIME_HOME / "work"          # transient pipeline artifacts (frames, audio)
PROJECTS_DIR = ELECTRO_HOME / "projects"  # rendered output, per project id
CACHE_DIR = RUNTIME_HOME / "cache"        # whisper models, yt-dlp downloads
if ELECTRO_HOME != RUNTIME_HOME and (ELECTRO_HOME / "cache").is_dir():
    # Retain an existing model cache so upgrades do not break offline work or
    # force large downloads. Fresh installations use LocalAppData.
    CACHE_DIR = ELECTRO_HOME / "cache"
LOGS_DIR = RUNTIME_HOME / "logs"
THUMBS_DIR = RUNTIME_HOME / "thumbs"

DB_PATH = ELECTRO_HOME / "electroshorts.db"
SETTINGS_VAULT_PATH = ELECTRO_HOME / ".settings_vault"
LICENSE_VAULT_PATH = ELECTRO_HOME / ".license_vault"

_dirs_ready = False


def ensure_dirs() -> None:
    global _dirs_ready
    if _dirs_ready:
        return
    for d in (ELECTRO_HOME, WORK_DIR, PROJECTS_DIR, CACHE_DIR, LOGS_DIR, THUMBS_DIR):
        d.mkdir(parents=True, exist_ok=True)
    _dirs_ready = True


# ---------------------------------------------------------------------------
# Network server settings (bound to loopback only — consumed by the Tauri shell)
# ---------------------------------------------------------------------------

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18080

# Timestamp used as the JSON-LD VideoObject `uploadDate` default.
import datetime as _datetime

STARTUP_ISO = _datetime.datetime.now(_datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

# CORS origins presented by the Tauri v2 webview plus the Vite dev server.
CORS_ORIGINS = [
    "tauri://localhost",
    "https://tauri.localhost",
    "http://tauri.localhost",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:5174",
    "http://127.0.0.1:5174",
]
if PACKAGED:
    CORS_ORIGINS = ["tauri://localhost", "https://tauri.localhost", "http://tauri.localhost"]

# ---------------------------------------------------------------------------
# Settings vault: encrypted-at-rest key/value store for API keys and options.
# Resolution order for every secret: encrypted vault -> environment variable.
# ---------------------------------------------------------------------------

_ENV_ALIASES: Dict[str, tuple] = {
    "gemini_api_key": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "groq_api_key": ("GROQ_API_KEY",),
    "assemblyai_api_key": ("ASSEMBLYAI_API_KEY",),
    "elevenlabs_api_key": ("ELEVENLABS_API_KEY", "ELEVEN_LABS_API_KEY"),
    "fal_key": ("FAL_KEY", "FAL_AI_KEY"),
    "synclabs_api_key": ("SYNCLABS_API_KEY", "SYNC_LABS_API_KEY"),
    "license_api_url": ("ELECTRO_LICENSE_API_URL",),
    "r2_access_key": ("R2_ACCESS_KEY_ID", "AWS_ACCESS_KEY_ID"),
    "r2_secret_key": ("R2_SECRET_ACCESS_KEY", "AWS_SECRET_ACCESS_KEY"),
}

API_KEY_SETTINGS: tuple = (
    "gemini_api_key",
    "groq_api_key",
    "assemblyai_api_key",
    "elevenlabs_api_key",
    "fal_key",
    "synclabs_api_key",
    "huggingface_token",
    "r2_access_key",
    "r2_secret_key",
)

# Non-secret defaults exposed through GET /api/settings and editable there.
DEFAULT_SETTINGS: Dict[str, str] = {
    "license_api_url": "",          # private ElectroShorts License API base URL
    "whisper_model": "auto",          # auto | base | small | large-v3-turbo
    "processing_mode": "offline",     # offline | fast_cloud
    "default_processing_mode": "offline",
    "priority_clip_count": "3",
    "youtube_cookie_browser": "none",  # none | firefox | chrome | edge
    "youtube_cookie_profile": "",      # optional yt-dlp browser profile name/path
    "hw_encoder": "auto",             # auto | h264_nvenc | h264_qsv | libx264
    "highlight_count": "6",           # clips requested from Gemini per video
    "subtitle_font": "Impact",        # Impact | Montserrat Black
    "subtitle_style": "lower_third",  # lower_third | center
    "target_language": "es",
    "ducking_db": "-16",
    "public_base_url": "https://watch.electroshorts.com",
    "r2_endpoint": "",                # https://<account>.r2.cloudflarestorage.com
    "r2_bucket": "",
    "r2_region": "auto",
    "output_dir": "",                 # empty -> PROJECTS_DIR
    "ollama_base_url": "http://127.0.0.1:11434/v1",
    "ollama_model": "llama3.1",
}

_vault_lock = threading.Lock()
_vault_cache: Optional[Dict[str, str]] = None
_startup_api_keys: Optional[Dict[str, str]] = None


def _load_vault() -> Dict[str, str]:
    global _vault_cache
    with _vault_lock:
        if _vault_cache is not None:
            return _vault_cache
        from utils import security

        try:
            _vault_cache = security.load_vault(SETTINGS_VAULT_PATH)
        except Exception:
            _vault_cache = {}
        return _vault_cache


def _save_vault(values: Dict[str, str]) -> None:
    global _vault_cache
    from utils import security

    with _vault_lock:
        security.save_vault(SETTINGS_VAULT_PATH, values)
        _vault_cache = values


def _resolve_saved_or_env(key: str, default: str = "") -> str:
    vault = _load_vault()
    if key in vault and vault[key] != "":
        return vault[key]
    for env_name in _ENV_ALIASES.get(key, ()):
        val = os.environ.get(env_name)
        if val:
            return val
    return DEFAULT_SETTINGS.get(key, default)


def snapshot_startup_api_keys() -> Dict[str, str]:
    """Capture active API keys at startup so edits apply after a restart."""
    global _startup_api_keys
    snapshot = {key: _resolve_saved_or_env(key) for key in API_KEY_SETTINGS}
    _startup_api_keys = snapshot
    return dict(snapshot)


def restart_required_for_api_keys() -> bool:
    if _startup_api_keys is None:
        return False
    return any(
        _startup_api_keys.get(key, "") != _resolve_saved_or_env(key)
        for key in API_KEY_SETTINGS
    )


def get_setting(key: str, default: str = "") -> str:
    """Resolve a setting: startup API snapshot (if initialized), vault, env, then default."""
    if _startup_api_keys is not None and key in _startup_api_keys:
        value = _startup_api_keys[key]
        return value if value != "" else default
    return _resolve_saved_or_env(key, default)


def set_setting(key: str, value: str) -> None:
    vault = dict(_load_vault())
    if value:
        vault[key] = value
    else:
        vault.pop(key, None)
    _save_vault(vault)


def set_settings_bulk(values: Dict[str, str]) -> None:
    vault = dict(_load_vault())
    for key, value in values.items():
        if value:
            vault[key] = value
        else:
            vault.pop(key, None)
    _save_vault(vault)


def has_setting(key: str) -> bool:
    return bool(get_setting(key))


def output_dir() -> Path:
    custom = get_setting("output_dir")
    base = Path(custom) if custom else PROJECTS_DIR
    base.mkdir(parents=True, exist_ok=True)
    return base


def fonts_dir() -> Path:
    """Bundled open-licensed TTF fonts for ASS burn-in."""
    return Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "assets" / "fonts"


def resolve_project_dir(project_id: str) -> Path:
    d = WORK_DIR / project_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def resolve_clip_dir(project_id: str, clip_id: str) -> Path:
    d = resolve_project_dir(project_id) / clip_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def runtime_snapshot() -> Dict[str, Any]:
    """Redacted settings payload for the frontend (never returns raw secrets)."""
    return {
        "version": APP_VERSION,
        "license_api_url": get_setting("license_api_url"),
        "home": str(ELECTRO_HOME),
        "db_path": str(DB_PATH),
        "whisper_model": get_setting("whisper_model"),
        "processing_mode": get_setting("processing_mode"),
        "default_processing_mode": get_setting("default_processing_mode"),
        "priority_clip_count": get_setting("priority_clip_count"),
        "youtube_cookie_browser": get_setting("youtube_cookie_browser"),
        "youtube_cookie_profile": get_setting("youtube_cookie_profile"),
        "hw_encoder": get_setting("hw_encoder"),
        "highlight_count": get_setting("highlight_count"),
        "subtitle_font": get_setting("subtitle_font"),
        "subtitle_style": get_setting("subtitle_style"),
        "target_language": get_setting("target_language"),
        "public_base_url": get_setting("public_base_url"),
        "r2_endpoint": get_setting("r2_endpoint"),
        "r2_bucket": get_setting("r2_bucket"),
        "output_dir": str(output_dir()),
        "has_gemini_key": bool(_resolve_saved_or_env("gemini_api_key")),
        "has_groq_key": bool(_resolve_saved_or_env("groq_api_key")),
        "has_assemblyai_key": bool(_resolve_saved_or_env("assemblyai_api_key")),
        "has_elevenlabs_key": bool(_resolve_saved_or_env("elevenlabs_api_key")),
        "has_fal_key": bool(_resolve_saved_or_env("fal_key")),
        "has_synclabs_key": bool(_resolve_saved_or_env("synclabs_api_key")),
        "has_r2_credentials": bool(_resolve_saved_or_env("r2_access_key")) and bool(_resolve_saved_or_env("r2_secret_key")),
        "has_huggingface_token": bool(_resolve_saved_or_env("huggingface_token")),
        "has_elevenlabs_voice": has_setting("elevenlabs_voice_id"),
        "has_cloned_voice": has_setting("cloned_voice_id"),
        "restart_required": restart_required_for_api_keys(),
    }
