"""Anomaly detector: consumer group "anomaly-detectors". Flags latencies far above a monitor's
recent normal, even while the site is still up (an early warning before an outage).

Method: rolling z-score. For each monitor, Redis keeps the last WINDOW successful latencies.
z = (latency - mean) / standard deviation. A latency is an anomaly when z >= Z_THRESHOLD and it
is at least MIN_DELTA_MS above the mean (so 40 ms -> 70 ms on a very stable site is not flagged).

Run with: python -m worker.anomaly
"""
import asyncio
import logging
import statistics
from dataclasses import dataclass

from core.db import SessionLocal
from core.logging import setup_logging
from core.models import Anomaly, Monitor
from worker import events
from worker.events import CheckEvent

GROUP = "anomaly-detectors"
WINDOW = 30  # latencies kept per monitor
MIN_SAMPLES = 10  # no verdict until the baseline is known
Z_THRESHOLD = 3.0
MIN_DELTA_MS = 100
COOLDOWN_SECONDS = 30 * 60  # at most one anomaly per monitor every 30 minutes

log = logging.getLogger("pulso.anomaly")


@dataclass(frozen=True)
class Verdict:
    is_anomaly: bool
    mean_ms: float | None
    z_score: float | None


def evaluate(history: list[int], latency_ms: int) -> Verdict:
    """Pure function: decides whether `latency_ms` is anomalous given the recent `history`."""
    if len(history) < MIN_SAMPLES:
        return Verdict(False, None, None)
    mean = statistics.fmean(history)
    stdev = statistics.pstdev(history)
    if stdev == 0:
        z = 0.0 if latency_ms == mean else float("inf")
    else:
        z = (latency_ms - mean) / stdev
    is_anomaly = z >= Z_THRESHOLD and latency_ms - mean >= MIN_DELTA_MS
    return Verdict(is_anomaly, mean, z)


def window_key(monitor_id: int) -> str:
    return f"pulso:latency:{monitor_id}"


async def handle_event(r, event_id: str, event: CheckEvent) -> Anomaly | None:
    if not event.ok or event.latency_ms is None:
        return None  # failures are the recorder's job; only latency of successful checks matters here

    key = window_key(event.monitor_id)
    history = [int(x) for x in await r.lrange(key, 0, WINDOW - 1)]
    verdict = evaluate(history, event.latency_ms)
    # The new value enters the window either way, so the baseline adapts to a lasting change
    await r.lpush(key, event.latency_ms)
    await r.ltrim(key, 0, WINDOW - 1)

    if not verdict.is_anomaly:
        return None
    # SET NX EX: only the first anomaly in the cooldown period is recorded
    if not await r.set(f"pulso:anomaly-cooldown:{event.monitor_id}", event_id, nx=True, ex=COOLDOWN_SECONDS):
        return None

    with SessionLocal() as db:
        if db.get(Monitor, event.monitor_id) is None:
            return None
        anomaly = Anomaly(
            monitor_id=event.monitor_id, detected_at=event.checked_at, latency_ms=event.latency_ms,
            baseline_ms=round(verdict.mean_ms), z_score=min(round(verdict.z_score, 2), 999.0),
        )
        db.add(anomaly)
        db.commit()
    log.warning("Latency anomaly", extra={
        "event": "latency_anomaly", "monitor_id": event.monitor_id, "latency_ms": event.latency_ms,
        "baseline_ms": anomaly.baseline_ms, "z_score": anomaly.z_score,
    })
    return anomaly


async def main() -> None:
    setup_logging()
    r = events.connect()
    await events.ensure_group(r, GROUP)
    consumer = events.consumer_name()
    log.info("Anomaly detector started", extra={"event": "anomaly_started", "consumer": consumer})

    async def handle(event_id: str, event: CheckEvent) -> None:
        await handle_event(r, event_id, event)

    while True:
        try:
            await events.consume_once(r, GROUP, consumer, handle)
        except Exception:
            log.exception("Anomaly loop failed", extra={"event": "anomaly_failed"})
            await asyncio.sleep(5)


if __name__ == "__main__":
    asyncio.run(main())
