"""Bounded production event logs. Callers supply safe fields, never credentials."""
from __future__ import annotations

import json
import logging
from logging.handlers import RotatingFileHandler
import re
import threading

import config

_lock = threading.Lock()
_configured = False


class RedactingFormatter(logging.Formatter):
    def format(self, record):
        message = super().format(record)
        # Provider HTTP errors can contain query-string credentials. Media URLs
        # carry only a transient session capability, but also must be redacted.
        message = re.sub(r"(?i)([?&](?:key|api_key|token|session|password)=)[^\s&\"']+", r"\1[redacted]", message)
        message = re.sub(r"(?i)(authorization[:=]\s*(?:bearer\s+)?)[^\s,\"']+", r"\1[redacted]", message)
        if config.ENGINE_TOKEN:
            message = message.replace(config.ENGINE_TOKEN, "[redacted]")
        message = re.sub(r"\b[A-Z0-9]{4}(?:-[A-Z0-9]{4}){3}\b", "[license redacted]", message)
        return message


def configure_logging():
    global _configured
    with _lock:
        if _configured:
            return
        config.ensure_dirs()
        handler = RotatingFileHandler(config.LOGS_DIR / "engine.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
        handler.setFormatter(RedactingFormatter("%(asctime)s %(levelname)s %(message)s"))
        logging.getLogger().addHandler(handler)
        logging.getLogger().setLevel(logging.INFO)
        for name in ("httpx", "httpcore", "botocore", "urllib3"):
            logging.getLogger(name).setLevel(logging.WARNING)
        _configured = True


def event(name: str, **fields):
    # Only whitelisted operational fields are persisted. In particular no
    # provider exception text, URLs, keys, device identifiers or customer data.
    allowed = {"version", "source", "reason", "port", "code"}
    safe = {key: value for key, value in fields.items() if key in allowed}
    logging.getLogger("electroshorts.release").info("%s %s", name, json.dumps(safe, sort_keys=True))
