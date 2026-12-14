"""Plan limits. The backend enforces them; the frontend only displays them."""
from dataclasses import dataclass
from enum import StrEnum


class Plan(StrEnum):
    FREE = "free"
    PRO = "pro"


@dataclass(frozen=True)
class PlanLimits:
    max_monitors: int
    min_interval_seconds: int
    history_days: int
    branded_status_page: bool  # True = shows "Powered by Pulso"
    ai_incident_summary: bool  # AI-written summary when an incident closes


PLAN_LIMITS: dict[Plan, PlanLimits] = {
    Plan.FREE: PlanLimits(max_monitors=5, min_interval_seconds=300, history_days=7, branded_status_page=True,
                          ai_incident_summary=False),
    Plan.PRO: PlanLimits(max_monitors=50, min_interval_seconds=60, history_days=90, branded_status_page=False,
                         ai_incident_summary=True),
}


def limits_for(plan: Plan) -> PlanLimits:
    return PLAN_LIMITS[plan]
