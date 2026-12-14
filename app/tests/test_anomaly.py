"""Tests for latency anomaly detection (rolling z-score)."""
import asyncio
from datetime import datetime, timezone

import pytest
import redis.asyncio as redis

from core.models import Anomaly, Monitor, User
from worker import anomaly
from worker.anomaly import MIN_SAMPLES, evaluate, handle_event
from worker.events import CheckEvent

STEADY = [200, 210, 190, 205, 195, 200, 215, 185, 200, 200]  # mean 200, stdev ~8


def test_no_verdict_until_enough_samples():
    assert not evaluate(STEADY[: MIN_SAMPLES - 1], 5000).is_anomaly


def test_big_spike_is_an_anomaly():
    v = evaluate(STEADY, 900)
    assert v.is_anomaly and v.mean_ms == pytest.approx(200) and v.z_score > 3


def test_normal_variation_is_not_an_anomaly():
    assert not evaluate(STEADY, 225).is_anomaly


def test_small_absolute_change_is_not_an_anomaly():
    # 40 -> 70 ms is a huge z-score on a very stable site, but users would never notice it
    assert not evaluate([40] * 10, 70).is_anomaly


def test_flat_history_with_big_jump_is_an_anomaly():
    assert evaluate([100] * 10, 600).is_anomaly


@pytest.fixture
def monitor(db):
    user = User(email="anom@test.com", password_hash="x", status_slug="anom-test")
    db.add(user)
    db.flush()
    m = Monitor(user_id=user.id, name="Shop", url="https://shop.example")
    db.add(m)
    db.flush()
    return m


def test_detector_records_one_anomaly_per_cooldown(db, monitor, redis_url, use_test_db):
    use_test_db(anomaly)
    now = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)

    async def go():
        r = redis.from_url(redis_url, decode_responses=True)
        results = []
        for i, latency in enumerate(STEADY + [900, 950]):
            results.append(await handle_event(r, f"{i}-0", CheckEvent(monitor.id, now, True, 200, latency, None)))
        failed = await handle_event(r, "99-0", CheckEvent(monitor.id, now, False, None, None, "Timeout"))
        await r.aclose()
        return results, failed

    results, failed = asyncio.run(go())
    found = [a for a in results if a is not None]
    assert len(found) == 1  # the second spike falls in the cooldown
    assert found[0].latency_ms == 900 and found[0].baseline_ms == 200
    assert failed is None  # failed checks are not latency anomalies
    assert db.query(Anomaly).filter_by(monitor_id=monitor.id).count() == 1
