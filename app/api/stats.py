"""Small statistics computed from the checks table."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from core.models import Check


def monitor_stats(db: Session, monitor_id: int) -> tuple[float | None, int | None]:
    """Returns (uptime % in the last 24 h, latency of the latest successful check)."""
    since = datetime.now(timezone.utc) - timedelta(hours=24)
    total, ok = db.execute(
        select(func.count(), func.sum(case((Check.ok.is_(True), 1), else_=0)))
        .where(Check.monitor_id == monitor_id, Check.checked_at >= since)
    ).one()
    uptime = round(100 * (ok or 0) / total, 2) if total else None

    last_latency = db.scalar(
        select(Check.latency_ms)
        .where(Check.monitor_id == monitor_id, Check.ok.is_(True))
        .order_by(Check.checked_at.desc())
        .limit(1)
    )
    return uptime, last_latency


def last_error(db: Session, monitor_id: int) -> str | None:
    """Error of the most recent check (None if it succeeded)."""
    return db.scalar(
        select(Check.error).where(Check.monitor_id == monitor_id).order_by(Check.checked_at.desc()).limit(1)
    )
