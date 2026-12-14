"""SLA analytics computed in PostgreSQL: uptime %, p95 latency, MTTR and SLA breaches."""
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.orm import Session

SLA_TARGET_PCT = 99.9  # a day below this uptime counts as an SLA breach

# Uptime and p95 over the whole period, from the raw checks
SUMMARY_SQL = text("""
    SELECT
        count(*) AS checks,
        round(100.0 * count(*) FILTER (WHERE ok) / NULLIF(count(*), 0), 3) AS uptime_pct,
        percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms)
            FILTER (WHERE ok AND latency_ms IS NOT NULL) AS p95_latency_ms
    FROM checks
    WHERE monitor_id = :monitor_id AND checked_at >= :since
""")

# One row per day. The window function adds a rolling 7-day uptime weighted by number of checks
DAILY_SQL = text("""
    SELECT
        day, checks, uptime_pct, p95_latency_ms,
        round(100.0 * sum(ok_checks) OVER last_7_days / sum(checks) OVER last_7_days, 3) AS rolling_7d_uptime_pct
    FROM daily_monitor_stats
    WHERE monitor_id = :monitor_id AND day >= :since_day
    WINDOW last_7_days AS (ORDER BY day ROWS BETWEEN 6 PRECEDING AND CURRENT ROW)
    ORDER BY day
""")

# MTTR = mean time to recovery of the incidents resolved in the period
INCIDENTS_SQL = text("""
    WITH period_incidents AS (
        SELECT started_at, resolved_at, coalesce(resolved_at, now()) - started_at AS duration
        FROM incidents
        WHERE monitor_id = :monitor_id AND coalesce(resolved_at, now()) >= :since
    )
    SELECT
        count(*) AS incidents,
        extract(epoch FROM avg(duration) FILTER (WHERE resolved_at IS NOT NULL)) AS mttr_seconds,
        extract(epoch FROM max(duration)) AS longest_seconds
    FROM period_incidents
""")


@dataclass
class DailyStats:
    day: date
    checks: int
    uptime_pct: float | None
    p95_latency_ms: float | None
    rolling_7d_uptime_pct: float | None


@dataclass
class Analytics:
    days: int
    checks: int
    uptime_pct: float | None
    p95_latency_ms: float | None
    incidents: int
    mttr_seconds: float | None
    longest_incident_seconds: float | None
    sla_target_pct: float
    sla_breach_days: int
    daily: list[DailyStats]


def as_float(value) -> float | None:
    return None if value is None else round(float(value), 3)


def monitor_analytics(db: Session, monitor_id: int, days: int, now: datetime | None = None) -> Analytics:
    now = now or datetime.now(timezone.utc)
    first_day = now.date() - timedelta(days=days - 1)  # `days` calendar days, today included
    since = datetime.combine(first_day, datetime.min.time(), tzinfo=timezone.utc)
    params = {"monitor_id": monitor_id, "since": since, "since_day": first_day}

    summary = db.execute(SUMMARY_SQL, params).one()
    incidents = db.execute(INCIDENTS_SQL, params).one()
    rows = {r.day: r for r in db.execute(DAILY_SQL, params)}

    # Days without checks are still listed (as gaps), so the chart has one bar per day
    daily = []
    for offset in range(days):
        day = first_day + timedelta(days=offset)
        r = rows.get(day)
        daily.append(DailyStats(
            day=day,
            checks=r.checks if r else 0,
            uptime_pct=as_float(r.uptime_pct) if r else None,
            p95_latency_ms=as_float(r.p95_latency_ms) if r else None,
            rolling_7d_uptime_pct=as_float(r.rolling_7d_uptime_pct) if r else None,
        ))

    return Analytics(
        days=days,
        checks=summary.checks,
        uptime_pct=as_float(summary.uptime_pct),
        p95_latency_ms=as_float(summary.p95_latency_ms),
        incidents=incidents.incidents,
        mttr_seconds=as_float(incidents.mttr_seconds),
        longest_incident_seconds=as_float(incidents.longest_seconds),
        sla_target_pct=SLA_TARGET_PCT,
        sla_breach_days=sum(1 for d in daily if d.uptime_pct is not None and d.uptime_pct < SLA_TARGET_PCT),
        daily=daily,
    )
