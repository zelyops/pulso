"""Shapes of the data going in and out of the API (validated by Pydantic)."""
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, HttpUrl

from core.models import MonitorStatus
from core.plans import Plan


class RegisterIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=72)  # bcrypt only uses the first 72 bytes


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    email: str
    plan: Plan
    status_slug: str
    max_monitors: int = 0
    min_interval_seconds: int = 0


class MonitorIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    url: HttpUrl
    interval_seconds: int = Field(default=300, ge=60, le=3600)


class MonitorUpdate(BaseModel):
    """All fields optional: only what is sent gets changed."""
    name: str | None = Field(default=None, min_length=1, max_length=100)
    url: HttpUrl | None = None
    interval_seconds: int | None = Field(default=None, ge=60, le=3600)
    is_active: bool | None = None


class MonitorOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    url: str
    interval_seconds: int
    is_active: bool
    status: MonitorStatus
    last_checked_at: datetime | None
    uptime_24h: float | None = None  # filled in by the list endpoint
    last_latency_ms: int | None = None
    last_error: str | None = None  # only while down: why the latest check failed
    hint: str | None = None  # suggested next step for last_error


class PublicMonitor(BaseModel):
    """What the public status page shows. No URLs: they may be private."""
    name: str
    status: MonitorStatus
    uptime_24h: float | None


class PublicStatus(BaseModel):
    slug: str
    branded: bool  # True = show "Powered by Pulso" (Free plan)
    monitors: list[PublicMonitor]


class IncidentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    started_at: datetime
    resolved_at: datetime | None
    cause: str | None
    hint: str | None = None  # suggested next step for cause (rule-based, not AI)
    ai_summary: str | None  # written by an AI model; the UI must label it as AI-generated
    ai_summary_at: datetime | None


class DailyStatsOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    day: date
    checks: int
    uptime_pct: float | None
    p95_latency_ms: float | None
    rolling_7d_uptime_pct: float | None


class AnalyticsOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    days: int
    checks: int
    uptime_pct: float | None
    p95_latency_ms: float | None
    incidents: int
    mttr_seconds: float | None
    longest_incident_seconds: float | None
    sla_target_pct: float
    sla_breach_days: int
    daily: list[DailyStatsOut]


class AnomalyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    detected_at: datetime
    latency_ms: int
    baseline_ms: int
    z_score: float
