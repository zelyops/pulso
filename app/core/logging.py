"""Structured logging: one JSON object per line in production, readable text in development.

Every log line can carry extra fields, for example:
    log.warning("Monitor went down", extra={"event": "monitor_down", "monitor_id": 7})
In production that line becomes:
    {"ts": "...", "level": "WARNING", "logger": "pulso.worker", "msg": "Monitor went down",
     "event": "monitor_down", "monitor_id": 7}
so it can be filtered with jq or sent to any log platform without parsing text.
"""
import json
import logging
import sys
from datetime import datetime, timezone

from core.config import settings

# Attributes every LogRecord has; anything else was passed with extra={...}
_RESERVED = set(vars(logging.makeLogRecord({}))) | {"message", "asctime", "taskName", "color_message"}


def extra_fields(record: logging.LogRecord) -> dict:
    return {k: v for k, v in vars(record).items() if k not in _RESERVED and not k.startswith("_")}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            **extra_fields(record),
        }
        if record.exc_info:
            data["exc"] = self.formatException(record.exc_info)
        return json.dumps(data, default=str)


class TextFormatter(logging.Formatter):
    """Development format: the usual line plus the extra fields as key=value."""

    def __init__(self) -> None:
        super().__init__("%(asctime)s %(levelname)s %(name)s: %(message)s")

    def format(self, record: logging.LogRecord) -> str:
        line = super().format(record)
        extras = " ".join(f"{k}={v}" for k, v in extra_fields(record).items())
        return f"{line} | {extras}" if extras else line


def setup_logging() -> None:
    use_json = (settings.log_format or ("json" if settings.environment == "prod" else "text")) == "json"
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter() if use_json else TextFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # hides one line per HTTP request
    # Uvicorn's own startup/error logs use the same format
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).handlers = []
        logging.getLogger(name).propagate = True
