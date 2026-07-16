from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class DeclarationOutcome(BaseModel):
    reminder_key: str
    action: Literal["created", "updated", "unchanged", "cancelled"]


class ReconciliationOutcome(BaseModel):
    """Per-declaration result of idempotently converging a Desired Reminder Plan."""

    schema_version: int = 1
    policy_id: str
    plan_digest: str
    outcomes: list[DeclarationOutcome] = Field(default_factory=list)
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    cancelled: int = 0
