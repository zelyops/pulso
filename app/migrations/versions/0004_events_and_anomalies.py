"""checks.event_id for idempotent event processing, and the anomalies table

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-14
"""
from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Old checks have no event id (NULL); a unique constraint allows many NULLs
    op.add_column("checks", sa.Column("event_id", sa.String(32), nullable=True))
    op.create_unique_constraint("uq_checks_event_id", "checks", ["event_id"])

    op.create_table(
        "anomalies",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("monitor_id", sa.Integer(), sa.ForeignKey("monitors.id", ondelete="CASCADE"), nullable=False),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("baseline_ms", sa.Integer(), nullable=False),
        sa.Column("z_score", sa.Float(), nullable=False),
    )
    op.create_index("ix_anomalies_monitor_time", "anomalies", ["monitor_id", "detected_at"])


def downgrade() -> None:
    op.drop_table("anomalies")
    op.drop_constraint("uq_checks_event_id", "checks", type_="unique")
    op.drop_column("checks", "event_id")
