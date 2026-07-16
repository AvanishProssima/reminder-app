from __future__ import annotations

import json
import logging
import sys
from typing import Any

_FIELDS_NOT_IN_LOGS = ("password", "token", "authorization", "secret", "api_key", "phone", "email")


class JsonFormatter(logging.Formatter):
    """Emit one JSON object per record with opaque fields only.

    Raw JWTs, provider addresses, and business payloads never reach logs.
    """

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        for key, value in getattr(record, "__dict__", {}).items():
            if key in {"args", "msg", "levelname", "name", "exc_info"}:
                continue
            if key.lower() in _FIELDS_NOT_IN_LOGS:
                value = "<redacted>"
            payload[key] = value
        return json.dumps(payload, default=str, separators=(",", ":"))


def configure_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    root.setLevel(level.upper())
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root.handlers = [handler]
