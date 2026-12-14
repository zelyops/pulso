"""Monitor CRUD. Plan limits are enforced here, never only in the frontend."""
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from api.analytics import monitor_analytics
from api.schemas import AnalyticsOut, AnomalyOut, IncidentOut, MonitorIn, MonitorOut, MonitorUpdate
from api.security import get_current_user
from api.stats import last_error, monitor_stats
from core.db import get_db
from core.models import Anomaly, Incident, Monitor, MonitorStatus, User
from core.plans import limits_for
from worker.diagnosis import hint_for

router = APIRouter(prefix="/monitors", tags=["monitors"])

UPGRADE = status.HTTP_402_PAYMENT_REQUIRED  # 402 = "you need the Pro plan"


def check_interval(user: User, interval: int) -> None:
    minimum = limits_for(user.plan).min_interval_seconds
    if interval < minimum:
        raise HTTPException(UPGRADE, f"Your plan allows checks every {minimum} s at most. Upgrade to Pro.")


def get_own_monitor(monitor_id: int, user: User, db: Session) -> Monitor:
    # Filtering by user_id stops anyone from reading or editing other users' monitors by changing the id
    monitor = db.scalar(select(Monitor).where(Monitor.id == monitor_id, Monitor.user_id == user.id))
    if monitor is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Monitor not found")
    return monitor


@router.get("", response_model=list[MonitorOut])
def list_monitors(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> list[MonitorOut]:
    monitors = db.scalars(select(Monitor).where(Monitor.user_id == user.id).order_by(Monitor.id)).all()
    result = []
    for m in monitors:
        uptime, latency = monitor_stats(db, m.id)
        error = last_error(db, m.id) if m.status == MonitorStatus.DOWN else None
        result.append(MonitorOut.model_validate(m).model_copy(update={
            "uptime_24h": uptime, "last_latency_ms": latency, "last_error": error, "hint": hint_for(error),
        }))
    return result


@router.post("", response_model=MonitorOut, status_code=status.HTTP_201_CREATED)
def create_monitor(
    data: MonitorIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> Monitor:
    limits = limits_for(user.plan)
    count = db.scalar(select(func.count()).select_from(Monitor).where(Monitor.user_id == user.id))
    if count >= limits.max_monitors:
        raise HTTPException(UPGRADE, f"Your plan allows {limits.max_monitors} monitors. Upgrade to Pro.")
    check_interval(user, data.interval_seconds)

    monitor = Monitor(user_id=user.id, name=data.name, url=str(data.url), interval_seconds=data.interval_seconds)
    db.add(monitor)
    db.commit()
    return monitor


@router.patch("/{monitor_id}", response_model=MonitorOut)
def update_monitor(
    monitor_id: int, data: MonitorUpdate, user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> Monitor:
    monitor = get_own_monitor(monitor_id, user, db)
    changes = data.model_dump(exclude_unset=True)
    if "interval_seconds" in changes:
        check_interval(user, changes["interval_seconds"])
    if "url" in changes:
        changes["url"] = str(changes["url"])
    for field, value in changes.items():
        setattr(monitor, field, value)
    db.commit()
    return monitor


@router.delete("/{monitor_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_monitor(monitor_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> None:
    db.delete(get_own_monitor(monitor_id, user, db))
    db.commit()


@router.get("/{monitor_id}/incidents", response_model=list[IncidentOut])
def list_incidents(
    monitor_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> list[IncidentOut]:
    """Latest incidents of one of your monitors, newest first."""
    monitor = get_own_monitor(monitor_id, user, db)
    incidents = db.scalars(
        select(Incident).where(Incident.monitor_id == monitor.id).order_by(Incident.started_at.desc()).limit(20)
    ).all()
    return [IncidentOut.model_validate(i).model_copy(update={"hint": hint_for(i.cause)}) for i in incidents]


@router.get("/{monitor_id}/analytics", response_model=AnalyticsOut)
def get_analytics(
    monitor_id: int,
    days: int | None = Query(default=None, ge=1, le=90),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> AnalyticsOut:
    """Uptime, p95 latency, MTTR and SLA breaches. The period is limited by the plan's history."""
    monitor = get_own_monitor(monitor_id, user, db)
    history = limits_for(user.plan).history_days
    if days is None:
        days = min(30, history)
    if days > history:
        raise HTTPException(UPGRADE, f"Your plan keeps {history} days of history. Upgrade to Pro.")
    return AnalyticsOut.model_validate(monitor_analytics(db, monitor.id, days))


@router.get("/{monitor_id}/anomalies", response_model=list[AnomalyOut])
def list_anomalies(
    monitor_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> list[Anomaly]:
    """Latest latency anomalies of one of your monitors, newest first."""
    monitor = get_own_monitor(monitor_id, user, db)
    return db.scalars(
        select(Anomaly).where(Anomaly.monitor_id == monitor.id).order_by(Anomaly.detected_at.desc()).limit(10)
    ).all()
