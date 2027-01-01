"""Inputs the Recipient Occurrence workflow starts with.

Kept to references and scalars (ADR 0029/0088): no message content, no channel
address, and no ERP truth travel through workflow history.
"""

from __future__ import annotations

import datetime

from pydantic import BaseModel


class OccurrenceInput(BaseModel):
    """Everything the workflow needs to drive one occurrence to an outcome."""

    occurrence_id: str
    reminder_key: str
    fire_at_utc: datetime.datetime
    schedule_version: int
    acknowledgement_window_seconds: int = 172800


class RescheduleSignal(BaseModel):
    """Raised by the Orchestration Adapter when a plan change moves the fire time."""

    fire_at_utc: datetime.datetime
    schedule_version: int


class CancelSignal(BaseModel):
    """Raised by the Orchestration Adapter when the occurrence was cancelled upstream."""

    schedule_version: int


class ChannelOutcomeSignal(BaseModel):
    """Raised by the Delivery Correlation Adapter from a Channel Message Event (ADR 0100)."""

    outcome: str
    event_id: str


class AcknowledgeSignal(BaseModel):
    """Raised when a Business Acknowledgement lands against this occurrence."""

    acknowledged_at: datetime.datetime


class OccurrenceStatus(BaseModel):
    """The query handler's view of the workflow; used by tests and the demo console."""

    phase: str
    fire_at_utc: datetime.datetime | None = None
    schedule_version: int = 1
    intent_digest: str | None = None
    delivery_invocation_id: str | None = None
    outcome: str | None = None
