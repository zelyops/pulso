import sqlalchemy as sa

"""Pulso tables: users, monitors, checks and incidents."""
from datetime import datetime
from enum import StrEnum

from sqlalchemy import BigInteger, Boolean, DateTime, Enum, Float, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from core.db import Base
from core.plans import Plan


class MonitorStatus(StrEnum):
    UNKNOWN = "unknown"  # not checked yet
    UP = "up"
    DOWN = "down"


def enum_column(enum_cls: type[StrEnum], name: str) -> Enum:
    # Store the value ("free"), not the member name ("FREE")
    return Enum(enum_cls, name=name, values_callable=lambda e: [m.value for m in e])


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    plan: Mapped[Plan] = mapped_column(enum_column(Plan, "plan"), default=Plan.FREE)
    # Part of the public status page URL: /s/<status_slug>
    status_slug: Mapped[str] = mapped_column(String(50), unique=True)
    stripe_customer_id: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    alerts_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=sa.true())

    monitors: Mapped[list["Monitor"]] = relationship(back_populates="user", cascade="all, delete-orphan")
    alerts_enabled: Mapped[bool] = mapped_column(default=True, server_default=sa.true())
    
class Monitor(Base):
    __tablename__ = "monitors"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    url: Mapped[str] = mapped_column(String(2048))
    interval_seconds: Mapped[int] = mapped_column(Integer, default=300)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Current state, stored to avoid recomputing it on every query
    status: Mapped[MonitorStatus] = mapped_column(
        enum_column(MonitorStatus, "monitor_status"), default=MonitorStatus.UNKNOWN
    )
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    user: Mapped[User] = relationship(back_populates="monitors")
    checks: Mapped[list["Check"]] = relationship(back_populates="monitor", cascade="all, delete-orphan")
    incidents: Mapped[list["Incident"]] = relationship(back_populates="monitor", cascade="all, delete-orphan")


class Check(Base):
    """A single check of a monitor. This is the fastest-growing table."""

    __tablename__ = "checks"
    # Typical query: "latest checks for this monitor"
    __table_args__ = (Index("ix_checks_monitor_time", "monitor_id", "checked_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    monitor_id: Mapped[int] = mapped_column(ForeignKey("monitors.id", ondelete="CASCADE"))
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    region: Mapped[str] = mapped_column(String(32), default="local")  # project 2 adds AWS regions
    ok: Mapped[bool] = mapped_column(Boolean)
    status_code: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)
    # Redis Stream id of the event this check came from. Unique, so a redelivered event is never saved twice
    event_id: Mapped[str | None] = mapped_column(String(32), unique=True)

    monitor: Mapped[Monitor] = relationship(back_populates="checks")


class Incident(Base):
    """A period during which a monitor was down. Open while resolved_at is None."""

    __tablename__ = "incidents"

    id: Mapped[int] = mapped_column(primary_key=True)
    monitor_id: Mapped[int] = mapped_column(ForeignKey("monitors.id", ondelete="CASCADE"), index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cause: Mapped[str | None] = mapped_column(Text)
    # AI-generated text: always shown with an "AI-generated" label
    ai_summary: Mapped[str | None] = mapped_column(Text)
    ai_summary_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    monitor: Mapped[Monitor] = relationship(back_populates="incidents")


class Anomaly(Base):
    """A latency far above the monitor's recent normal, while the site was still up."""

    __tablename__ = "anomalies"
    __table_args__ = (Index("ix_anomalies_monitor_time", "monitor_id", "detected_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    monitor_id: Mapped[int] = mapped_column(ForeignKey("monitors.id", ondelete="CASCADE"))
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    latency_ms: Mapped[int] = mapped_column(Integer)
    baseline_ms: Mapped[int] = mapped_column(Integer)  # mean of the recent window
    z_score: Mapped[float] = mapped_column(Float)
