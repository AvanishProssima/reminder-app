from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from contracts.v1.identifiers import ResourceReference


class SuppressionCondition(BaseModel):
    """A field-based rule that removes a subject from the desired set."""

    field: str
    operator: Literal["in", "not_in", "equals"]
    values: list[str]


class ReminderPolicy(BaseModel):
    """Minimal-but-real Reminder Policy subset exercised by the M2 evaluator.

    The full policy (audience-completion rule, escalation, acknowledgement contract,
    Effect Envelope binding) is layered on in later milestones; the evaluator only
    needs the fields below to produce deterministic Desired Reminders.
    """

    schema_version: int = 1
    policy_id: str
    version: int

    subject_resource_type: str
    event_type: str
    reminder_key_namespace: str

    anchor_field: str
    offset_days: int
    direction: Literal["before", "after"] = "before"
    fire_local_time: str = "09:00"
    timezone: str = "Asia/Kolkata"
    business_calendar_ref: ResourceReference | None = None

    channel: str = "whatsapp"
    suppressions: list[SuppressionCondition] = Field(default_factory=list)
