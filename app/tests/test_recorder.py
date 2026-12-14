"""Integration tests for the recorder: state machine on events, and no duplicates on redelivery."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from core.models import Check, Incident, Monitor, MonitorStatus, User
from worker.events import CheckEvent
from worker.recorder import process_event

T0 = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def monitor(db):
    user = User(email="rec@test.com", password_hash="x", status_slug="rec-test")
    db.add(user)
    db.flush()
    m = Monitor(user_id=user.id, name="Shop", url="https://shop.example", status=MonitorStatus.UP)
    db.add(m)
    db.flush()
    return m


def event(monitor, minute, ok):
    return CheckEvent(monitor.id, T0 + timedelta(minutes=minute), ok, 200 if ok else 502,
                      150 if ok else None, None if ok else "HTTP 502")


def test_two_failures_open_an_incident_and_recovery_closes_it(db, monitor):
    assert process_event(db, "1-0", event(monitor, 0, ok=False)) is None  # one blip: no alert
    down = process_event(db, "2-0", event(monitor, 1, ok=False))
    assert down.went_down and down.reason == "HTTP 502"
    up = process_event(db, "3-0", event(monitor, 5, ok=True))
    assert not up.went_down and up.incident_id is not None

    incident = db.get(Incident, up.incident_id)
    assert incident.started_at == T0 + timedelta(minutes=1)  # the time of the check, not of processing
    assert incident.resolved_at == T0 + timedelta(minutes=5)
    assert monitor.status == MonitorStatus.UP


def test_redelivered_event_is_not_saved_twice(db, monitor):
    process_event(db, "1-0", event(monitor, 0, ok=False))
    process_event(db, "2-0", event(monitor, 1, ok=False))
    assert process_event(db, "2-0", event(monitor, 1, ok=False)) is None  # same id again
    checks = db.scalar(select(func.count()).select_from(Check).where(Check.monitor_id == monitor.id))
    incidents = db.scalar(select(func.count()).select_from(Incident).where(Incident.monitor_id == monitor.id))
    assert checks == 2 and incidents == 1


def test_event_for_deleted_monitor_is_ignored(db):
    ghost = CheckEvent(999_999, T0, True, 200, 100, None)
    assert process_event(db, "9-0", ghost) is None
