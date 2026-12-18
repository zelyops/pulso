"""Recorder: consumer group "recorders". Saves each check event to PostgreSQL, updates the monitor
state, opens and closes incidents, and sends alerts.

Run with: python -m worker.recorder   (several replicas can run at once: they share the group)
"""
import asyncio
import logging
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from core.db import SessionLocal
from core.logging import setup_logging
from core.models import Check, Incident, Monitor
from core.plans import limits_for
from worker import events
from worker.alerts import Alert, send_alert
from worker.events import CheckEvent
from worker.state import Transition, next_state
from worker.summary import IncidentFacts, SummaryProvider, provider_from_settings, summarize_incident

GROUP = "recorders"

log = logging.getLogger("pulso.recorder")


def now() -> datetime:
    return datetime.now(timezone.utc)


def process_event(db: Session, event_id: str, event: CheckEvent) -> Alert | None:
    """Saves one check and applies the state machine. Does not commit.

    Idempotent: an event that was already saved (same event_id) is skipped, so a redelivered
    event never creates a duplicate check, incident or alert.
    """
    if db.scalar(select(Check.id).where(Check.event_id == event_id)) is not None:
        log.info("Duplicate event skipped", extra={"event": "event_duplicate", "event_id": event_id})
        return None
    # FOR UPDATE: if two recorders get events of the same monitor, they update it one at a time
    monitor = db.scalar(select(Monitor).where(Monitor.id == event.monitor_id).with_for_update())
    if monitor is None:  # deleted after the check was published
        return None

    db.add(Check(
        monitor_id=monitor.id, checked_at=event.checked_at, ok=event.ok, status_code=event.status_code,
        latency_ms=event.latency_ms, error=event.error, event_id=event_id,
    ))
    monitor.status, monitor.consecutive_failures, transition = next_state(
        monitor.status, monitor.consecutive_failures, event.ok
    )

    if transition == Transition.WENT_DOWN:
        db.add(Incident(monitor_id=monitor.id, started_at=event.checked_at, cause=event.error))
        log.warning("Monitor went down", extra={"event": "monitor_down", "monitor_id": monitor.id,
                                                "error": event.error})
        if not monitor.user.alerts_enabled:
            return None  # incident is saved; we only skip the email
        return Alert(monitor.user.email, monitor.name, monitor.url, went_down=True, reason=event.error)
    if transition == Transition.RECOVERED:
        open_incident = db.scalar(
            select(Incident).where(Incident.monitor_id == monitor.id, Incident.resolved_at.is_(None))
        )
        if open_incident:
            open_incident.resolved_at = event.checked_at
        log.info("Monitor recovered", extra={
            "event": "monitor_recovered", "monitor_id": monitor.id,
            "incident_id": open_incident.id if open_incident else None,
            "down_seconds": int((open_incident.resolved_at - open_incident.started_at).total_seconds())
            if open_incident else None,
        })
        if not monitor.user.alerts_enabled:
            return None  # incident is closed; we only skip the email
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

    def ok_latency(*conditions) -> int | None:
        return db.scalar(
            select(Check.latency_ms).where(Check.monitor_id == monitor.id, Check.ok.is_(True), *conditions)
            .order_by(Check.checked_at.desc()).limit(1)
        )

    return IncidentFacts(
        monitor_name=monitor.name,
        started_at=incident.started_at,
        resolved_at=incident.resolved_at,
        cause=incident.cause,
        failed_errors=[e or "unknown" for e in failed_errors],
        latency_before_ms=ok_latency(Check.checked_at < window_start),
        latency_after_ms=ok_latency(),  # the recovery check is the newest successful one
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


async def main() -> None:
    setup_logging()
    r = events.connect()
    await events.ensure_group(r, GROUP)
    consumer = events.consumer_name()
    log.info("Recorder started", extra={"event": "recorder_started", "consumer": consumer})

    async with httpx.AsyncClient() as ai_client:
        provider = provider_from_settings(ai_client)
        log.info("AI incident summaries %s", "enabled" if provider else "disabled (no GEMINI_API_KEY)",
                 extra={"event": "ai_config", "ai_enabled": provider is not None})

        async def handle(event_id: str, event: CheckEvent) -> None:
            with SessionLocal() as db:
                alert = process_event(db, event_id, event)
                db.commit()  # save first: an email never announces something that was not stored
            if alert:
                await asyncio.to_thread(send_alert, alert)  # SMTP is blocking
                if provider and alert.incident_id:
                    await add_ai_summary(provider, alert.incident_id)

        while True:
            try:
                await events.consume_once(r, GROUP, consumer, handle)
            except Exception:
                # Redis or the database is unreachable: wait and try again
                log.exception("Recorder loop failed", extra={"event": "recorder_failed"})
                await asyncio.sleep(5)


if __name__ == "__main__":
    asyncio.run(main())
