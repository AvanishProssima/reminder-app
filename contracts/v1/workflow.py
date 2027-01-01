"""Inputs the Recipient Occurrence workflow starts with.

Kept to references and scalars (ADR 0029/0088): no message content, no channel
address, and no ERP truth travel through workflow history.
"""

from __future__ import annotations

import datetime
from typing import Literal

from pydantic import BaseModel

from contracts.v1.delivery import ProviderOutcome

#: The workflow's phase labels: FSM states while running, plus the two waiting
#: rooms and the escalation step, which are orchestration phases, not row states.
Phase = Literal[
    "scheduled",
    "revalidating",
    "preparing",
    "effect_releasing",
    "delivery_pending",
    "awaiting_acknowledgement",
    "escalating",
    "satisfied",
    "cancelled",
    "suppressed",
    "failed",
    "indeterminate",
    "escalation_evaluated",
]


class OccurrenceInput(BaseModel):
    """Everything the workflow needs to drive one occurrence to an outcome.

    References and scalars only: the reminder key, template, and recipient identity
    all live in the Reminder App's own database (ADR 0029).
    """

    occurrence_id: str
    fire_at_utc: datetime.datetime
    schedule_version: int
    acknowledgement_window_seconds: int = 172800


class RescheduleSignal(BaseModel):
    """Raised by the Orchestration Adapter when a plan change moves the fire time."""

    fire_at_utc: datetime.datetime
    schedule_version: int


class CancelSignal(BaseModel):
    """Raised by the Orchestration Adapter when the occurrence was cancelled upstream.

    Empty by design: the fence checks the row's Effect Boundary, not the signal.
    """


class ChannelOutcomeSignal(BaseModel):
    """Raised by the Delivery Correlation Adapter from a Channel Message Event (ADR 0100)."""

    outcome: ProviderOutcome
    event_id: str


class AcknowledgeSignal(BaseModel):
    """Raised when a Business Acknowledgement lands against this occurrence."""

    acknowledged_at: datetime.datetime


class OccurrenceStatus(BaseModel):
    """The query handler's view of the workflow; used by tests and the demo console."""

    phase: Phase
    fire_at_utc: datetime.datetime | None = None
    schedule_version: int = 1
    intent_digest: str | None = None
    delivery_invocation_id: str | None = None
    outcome: str | None = None
