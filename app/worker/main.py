"""Worker: every few seconds, checks the monitors that are due and records the results.

Run with: python -m worker.main
"""
import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session, selectinload

from core.db import SessionLocal
from core.logging import setup_logging
from core.models import Check, Incident, Monitor, User
from core.plans import PLAN_LIMITS, limits_for
from worker.alerts import Alert, send_alert
from worker.checker import CheckResult, check_url
from worker.state import Transition, next_state
from worker.summary import IncidentFacts, SummaryProvider, provider_from_settings, summarize_incident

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
        .options(selectinload(Monitor.user))
        .where(Monitor.is_active.is_(True))
        .where(or_(Monitor.last_checked_at.is_(None), Monitor.last_checked_at <= now() - timedelta(seconds=60)))
    ).all()
    # Exact interval check in Python (the SQL filter above only narrows the list)
    return [
        m for m in monitors
        if m.last_checked_at is None or now() - m.last_checked_at >= timedelta(seconds=m.interval_seconds)
    ]


def record_result(db: Session, monitor: Monitor, result: CheckResult) -> Alert | None:
    """Saves the check, updates the monitor state and returns an alert if the state changed."""
    db.add(Check(
        monitor_id=monitor.id, ok=result.ok, status_code=result.status_code,
        latency_ms=result.latency_ms, error=result.error,
    ))
    monitor.last_checked_at = now()
    monitor.status, monitor.consecutive_failures, transition = next_state(
        monitor.status, monitor.consecutive_failures, result.ok
    )

    if transition == Transition.WENT_DOWN:
        db.add(Incident(monitor_id=monitor.id, cause=result.error))
        log.warning("Monitor went down", extra={"event": "monitor_down", "monitor_id": monitor.id,
                                                "error": result.error})
        return Alert(monitor.user.email, monitor.name, monitor.url, went_down=True, reason=result.error)
    if transition == Transition.RECOVERED:
        open_incident = db.scalar(
            select(Incident).where(Incident.monitor_id == monitor.id, Incident.resolved_at.is_(None))
        )
        if open_incident:
            open_incident.resolved_at = now()
        log.info("Monitor recovered", extra={
            "event": "monitor_recovered", "monitor_id": monitor.id,
            "incident_id": open_incident.id if open_incident else None,
            "down_seconds": int((open_incident.resolved_at - open_incident.started_at).total_seconds())
            if open_incident else None,
        })
        return Alert(
            monitor.user.email, monitor.name, monitor.url, went_down=False,
            incident_id=open_incident.id if open_incident else None,
        )
    return None


def incident_facts(db: Session, incident: Incident) -> IncidentFacts:
    """Collects the data the AI may see. Built from the database only, never from user secrets."""
    monitor = incident.monitor
    # The first failed check happens before the incident opens (2 failures are needed)
    window_start = incident.started_at - timedelta(seconds=2 * monitor.interval_seconds)
    failed_errors = db.scalars(
        select(Check.error).where(
            Check.monitor_id == monitor.id, Check.ok.is_(False),
            Check.checked_at >= window_start, Check.checked_at <= incident.resolved_at,
        )
    ).all()

    def ok_latency(*conditions, newest: bool) -> int | None:
        order = Check.checked_at.desc() if newest else Check.checked_at.asc()
        return db.scalar(
            select(Check.latency_ms).where(Check.monitor_id == monitor.id, Check.ok.is_(True), *conditions)
            .order_by(order).limit(1)
        )

    return IncidentFacts(
        monitor_name=monitor.name,
        started_at=incident.started_at,
        resolved_at=incident.resolved_at,
        cause=incident.cause,
        failed_errors=[e or "unknown" for e in failed_errors],
        latency_before_ms=ok_latency(Check.checked_at < window_start, newest=True),
        latency_after_ms=ok_latency(newest=True),  # the recovery check is the newest successful one
    )


async def add_ai_summary(provider: SummaryProvider, incident_id: int) -> None:
    """Writes the AI summary of a closed incident, only for plans that include it."""
    with SessionLocal() as db:
        incident = db.get(Incident, incident_id)
        if incident is None or incident.resolved_at is None:
            return
        if not limits_for(incident.monitor.user.plan).ai_incident_summary:
            return
        facts = incident_facts(db, incident)
    summary = await summarize_incident(provider, facts)  # no DB session open while waiting on the API
    if summary is None:
        return
    with SessionLocal() as db:
        incident = db.get(Incident, incident_id)
        incident.ai_summary, incident.ai_summary_at = summary, now()
        db.commit()
    log.info("AI summary saved", extra={"event": "ai_summary_saved", "incident_id": incident_id})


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


async def run_tick(
    client: httpx.AsyncClient, semaphore: asyncio.Semaphore, provider: SummaryProvider | None = None
) -> None:
    started = time.perf_counter()
    with SessionLocal() as db:
        monitors = due_monitors(db)
        if not monitors:
            return

        async def limited_check(m: Monitor) -> CheckResult:
            async with semaphore:
                return await check_url(client, m.url)

        # All due monitors are checked in parallel, not one after another
        results = await asyncio.gather(*(limited_check(m) for m in monitors))
        alerts = [record_result(db, m, r) for m, r in zip(monitors, results)]
        db.commit()  # save first: an email never announces something that was not stored
        log.info("Tick done", extra={
            "event": "tick", "checked": len(monitors), "failed": sum(not r.ok for r in results),
            "duration_ms": int((time.perf_counter() - started) * 1000),
        })

    for alert in filter(None, alerts):
        # SMTP is blocking, so it runs in a thread to keep the event loop free
        await asyncio.to_thread(send_alert, alert)
        if provider and alert.incident_id:
            await add_ai_summary(provider, alert.incident_id)


async def main() -> None:
    setup_logging()
    log.info("Worker started", extra={"event": "worker_started"})
    semaphore = asyncio.Semaphore(MAX_CONCURRENT_CHECKS)
    last_cleanup = now() - CLEANUP_EVERY
    headers = {"User-Agent": "PulsoMonitor/0.1"}
    async with httpx.AsyncClient(headers=headers) as client, httpx.AsyncClient() as ai_client:
        provider = provider_from_settings(ai_client)
        log.info("AI incident summaries %s", "enabled" if provider else "disabled (no GEMINI_API_KEY)",
                 extra={"event": "ai_config", "ai_enabled": provider is not None})
        while True:
            try:
                await run_tick(client, semaphore, provider)
                if now() - last_cleanup >= CLEANUP_EVERY:
                    with SessionLocal() as db:
                        cleanup_old_checks(db)
                    last_cleanup = now()
            except Exception:
                # One bad tick must not kill the worker
                log.exception("Tick failed", extra={"event": "tick_failed"})
            await asyncio.sleep(TICK_SECONDS)


if __name__ == "__main__":
    asyncio.run(main())
