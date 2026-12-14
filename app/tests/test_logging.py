"""Tests for structured logs: JSON lines with extra fields, and one request log with an id."""
import json
import logging

from fastapi.testclient import TestClient

from api.main import app  # imported first: it configures logging, then pytest's caplog can attach
from core.logging import JsonFormatter, TextFormatter


def make_record(**extra) -> logging.LogRecord:
    record = logging.makeLogRecord({"name": "pulso.worker", "levelname": "WARNING", "msg": "Monitor %s down",
                                    "args": ("Shop",)})
    record.__dict__.update(extra)
    return record


def test_json_line_has_standard_and_extra_fields():
    data = json.loads(JsonFormatter().format(make_record(event="monitor_down", monitor_id=7)))
    assert data["msg"] == "Monitor Shop down" and data["level"] == "WARNING" and data["logger"] == "pulso.worker"
    assert data["event"] == "monitor_down" and data["monitor_id"] == 7
    assert data["ts"].endswith("+00:00")


def test_json_line_includes_exception():
    try:
        raise ValueError("boom")
    except ValueError:
        import sys
        record = make_record()
        record.exc_info = sys.exc_info()
    assert "ValueError: boom" in json.loads(JsonFormatter().format(record))["exc"]


def test_text_format_shows_extras():
    line = TextFormatter().format(make_record(event="tick", checked=3))
    assert "Monitor Shop down" in line and "event=tick checked=3" in line


def test_requests_get_an_id_and_one_log_line(caplog):
    client = TestClient(app)
    with caplog.at_level(logging.INFO, logger="pulso.api"):
        response = client.get("/login", headers={"X-Request-ID": "abc123"})
    assert response.headers["X-Request-ID"] == "abc123"
    [record] = [r for r in caplog.records if getattr(r, "event", None) == "request"]
    assert record.path == "/login" and record.status == 200 and record.request_id == "abc123"


def test_static_files_are_not_logged(caplog):
    with caplog.at_level(logging.INFO, logger="pulso.api"):
        TestClient(app).get("/static/style.css")
    assert not [r for r in caplog.records if getattr(r, "event", None) == "request"]
