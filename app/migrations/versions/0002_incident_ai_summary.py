"""incidents: add AI summary columns

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-14
"""
from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("incidents", sa.Column("ai_summary", sa.Text(), nullable=True))
    op.add_column("incidents", sa.Column("ai_summary_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("incidents", "ai_summary_at")
    op.drop_column("incidents", "ai_summary")
