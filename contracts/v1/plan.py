from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from contracts.v1.canonical import digest
from contracts.v1.identifiers import PersonReference, ResourceReference


class ScheduleIntent(BaseModel):
    """Inputs to Schedule Materialization (fully materialized to UTC in M4, ADR 0091).

    The evaluator records what was read and the rule applied; it does not interpret
    business time itself.
    """

    anchor_field: str
    anchor_value: str
    offset_days: int
    direction: Literal["before", "after"]
    fire_local_time: str
    timezone: str
    business_calendar_ref: ResourceReference | None = None


class DesiredReminder(BaseModel):
    """A typed declaration of the Reminder state that should exist for one subject."""

    reminder_key: str
    policy_id: str
    policy_version: int
    subject: ResourceReference
    event_type: str
    audience: list[PersonReference]
    schedule: ScheduleIntent
    evidence_digest: str
    explanation: str = ""


class DesiredReminderPlan(BaseModel):
    """Content-addressed, side-effect-free evaluation output (ADR 0089).

    ``plan_digest`` is computed over every field except itself, so the plan is
    reproducible byte-for-byte from its inputs.
    """

    schema_version: int = 1
    policy_id: str
    policy_version: int
    evaluator_release: str
    evidence_bundle_digest: str
    desired: list[DesiredReminder] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)
    unchanged: list[str] = Field(default_factory=list)
    explanations: list[str] = Field(default_factory=list)
    plan_digest: str = ""


def compute_plan_digest(plan: DesiredReminderPlan) -> str:
    data = plan.model_dump(mode="json")
    data.pop("plan_digest", None)
    return digest(data)
