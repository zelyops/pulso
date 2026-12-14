"""Integration tests: SLA analytics computed by PostgreSQL on known data."""
from datetime import datetime, timedelta, timezone

import pytest

from api.analytics import SLA_TARGET_PCT, monitor_analytics
from core.models import Check, Incident, Monitor, User

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
TODAY_NOON = NOW
YESTERDAY_NOON = NOW - timedelta(days=1)


@pytest.fixture
def monitor(db):
    user = User(email="sla@test.com", password_hash="x", status_slug="sla-test")
    db.add(user)
    db.flush()
    m = Monitor(user_id=user.id, name="Shop", url="https://shop.example")
    db.add(m)
    db.flush()
    return m


def add_checks(db, monitor, day_noon, ok_latencies, failures=0):
    """Adds one check per minute: successes with the given latencies, then `failures` failed checks."""
    for i, latency in enumerate(ok_latencies):
        db.add(Check(monitor_id=monitor.id, checked_at=day_noon + timedelta(minutes=i), ok=True, latency_ms=latency))
    for i in range(failures):
        db.add(Check(monitor_id=monitor.id, checked_at=day_noon + timedelta(minutes=500 + i), ok=False,
                     error="HTTP 502"))
    db.flush()


def test_uptime_p95_and_breaches(db, monitor):
    add_checks(db, monitor, YESTERDAY_NOON, ok_latencies=[100] * 10)  # 100% uptime
    add_checks(db, monitor, TODAY_NOON, ok_latencies=list(range(10, 201, 10)) * 9, failures=20)  # 180 ok, 20 down

    a = monitor_analytics(db, monitor.id, days=7, now=NOW)

    assert a.checks == 210
    assert a.uptime_pct == pytest.approx(100 * 190 / 210, abs=0.001)
    assert a.daily[-1].uptime_pct == 90.0 and a.daily[-2].uptime_pct == 100.0
    assert a.sla_breach_days == 1  # only today is below the target
    assert a.sla_target_pct == SLA_TARGET_PCT
    # p95 of 10..200 (step 10) repeated, plus ten 100s: PostgreSQL interpolates between values
    assert 190 <= a.p95_latency_ms <= 200
    assert a.daily[-1].rolling_7d_uptime_pct == pytest.approx(100 * 190 / 210, abs=0.001)


def test_days_without_checks_are_gaps(db, monitor):
    add_checks(db, monitor, TODAY_NOON, ok_latencies=[50])
    a = monitor_analytics(db, monitor.id, days=7, now=NOW)
    assert len(a.daily) == 7
    assert [d.checks for d in a.daily[:-1]] == [0] * 6 and a.daily[0].uptime_pct is None
    assert a.sla_breach_days == 0  # no data is not a breach


def test_mttr_uses_resolved_incidents(db, monitor):
    db.add_all([
        Incident(monitor_id=monitor.id, started_at=NOW - timedelta(hours=5), resolved_at=NOW - timedelta(hours=4, minutes=50)),
        Incident(monitor_id=monitor.id, started_at=NOW - timedelta(hours=3), resolved_at=NOW - timedelta(hours=2, minutes=30)),
        Incident(monitor_id=monitor.id, started_at=NOW - timedelta(days=30), resolved_at=NOW - timedelta(days=30) + timedelta(minutes=5)),
    ])
    db.flush()
    a = monitor_analytics(db, monitor.id, days=7, now=NOW)
    assert a.incidents == 2  # the one from 30 days ago is outside the period
    assert a.mttr_seconds == pytest.approx((10 + 30) / 2 * 60)
    assert a.longest_incident_seconds == pytest.approx(30 * 60)


def test_empty_monitor(db, monitor):
    a = monitor_analytics(db, monitor.id, days=30, now=NOW)
    assert a.checks == 0 and a.uptime_pct is None and a.p95_latency_ms is None
    assert a.incidents == 0 and a.mttr_seconds is None
