"""daily_monitor_stats view: checks, uptime and latency per monitor per UTC day

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-14
"""
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # A plain view: always up to date, and the (monitor_id, checked_at) index keeps it fast
    op.execute("""
        CREATE VIEW daily_monitor_stats AS
        SELECT
            monitor_id,
            (checked_at AT TIME ZONE 'UTC')::date AS day,
            count(*) AS checks,
            count(*) FILTER (WHERE ok) AS ok_checks,
            round(100.0 * count(*) FILTER (WHERE ok) / count(*), 3) AS uptime_pct,
            percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms)
                FILTER (WHERE ok AND latency_ms IS NOT NULL) AS p95_latency_ms
        FROM checks
        GROUP BY monitor_id, day
    """)


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS daily_monitor_stats")
