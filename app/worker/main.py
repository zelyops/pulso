"""Checker (the "worker" service): every few seconds, checks the monitors that are due and
publishes one event per check to Redis Streams. It does not save results or send alerts:
the recorder and the anomaly detector consume the events (see worker/events.py).

Run with: python -m worker.main
"""
import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from core.db import SessionLocal
from core.logging import setup_logging
from core.models import Check, Monitor, User
from core.plans import PLAN_LIMITS
from worker import events
from worker.checker import CheckResult, check_url
from worker.events import CheckEvent

TICK_SECONDS = 15  # how often we look for due monitors
MAX_CONCURRENT_CHECKS = 20  # limits simultaneous HTTP requests
CLEANUP_EVERY = timedelta(hours=1)

log = logging.getLogger("pulso.worker")


def now() -> datetime:
    return datetime.now(timezone.utc)


def due_monitors(db: Session) -> list[Monitor]:
    """Active monitors never checked, or whose interval has already passed."""
    monitors = db.scalars(
        select(Monitor)
        .where(Monitor.is_active.is_(True))
        .where(or_(Monitor.last_checked_at.is_(None), Monitor.last_checked_at <= now() - timedelta(seconds=60)))
    ).all()
    # Exact interval check in Python (the SQL filter above only narrows the list)
    return [
        m for m in monitors
        if m.last_checked_at is None or now() - m.last_checked_at >= timedelta(seconds=m.interval_seconds)
    ]


def cleanup_old_checks(db: Session) -> None:
    """Deletes checks older than each plan's history limit."""
    deleted = 0
    for plan, limits in PLAN_LIMITS.items():
        cutoff = now() - timedelta(days=limits.history_days)
        user_monitors = select(Monitor.id).join(User).where(User.plan == plan)
        result = db.execute(delete(Check).where(Check.monitor_id.in_(user_monitors), Check.checked_at < cutoff))
        deleted += result.rowcount
    db.commit()
    log.info("Old checks cleaned up", extra={"event": "cleanup", "deleted_checks": deleted})


async def run_tick(client: httpx.AsyncClient, semaphore: asyncio.Semaphore, r) -> None:
    started = time.perf_counter()
    with SessionLocal() as db:
        monitors = due_monitors(db)
        if not monitors:
            return

        async def check_and_publish(m: Monitor) -> CheckResult:
            async with semaphore:
                checked_at = now()
                result = await check_url(client, m.url)
            await events.publish(r, CheckEvent(
                monitor_id=m.id, checked_at=checked_at, ok=result.ok, status_code=result.status_code,
                latency_ms=result.latency_ms, error=result.error,
            ))
            m.last_checked_at = checked_at  # scheduling belongs to the checker; the state to the recorder
            return result

        # All due monitors are checked in parallel, not one after another
        results = await asyncio.gather(*(check_and_publish(m) for m in monitors))
        db.commit()
    log.info("Tick done", extra={
        "event": "tick", "checked": len(monitors), "failed": sum(not res.ok for res in results),
        "duration_ms": int((time.perf_counter() - started) * 1000),
    })


async def main() -> None:
    setup_logging()
    log.info("Worker started", extra={"event": "worker_started"})
    r = events.connect()
    semaphore = asyncio.Semaphore(MAX_CONCURRENT_CHECKS)
    last_cleanup = now() - CLEANUP_EVERY
    headers = {"User-Agent": "PulsoMonitor/0.1"}
    async with httpx.AsyncClient(headers=headers) as client:
        while True:
            try:
                await run_tick(client, semaphore, r)
                if now() - last_cleanup >= CLEANUP_EVERY:
                    with SessionLocal() as db:
                        cleanup_old_checks(db)
                    last_cleanup = now()
            except Exception:
                # One bad tick must not kill the worker (e.g. Redis briefly unreachable)
                log.exception("Tick failed", extra={"event": "tick_failed"})
            await asyncio.sleep(TICK_SECONDS)


if __name__ == "__main__":
    asyncio.run(main())
