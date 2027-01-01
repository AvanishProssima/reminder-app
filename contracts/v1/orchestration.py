"""Orchestration contracts (ADR 0027 — one Temporal workflow per Recipient Occurrence).

The Orchestration Adapter is a *Consumer*: a Work Outbox guarantees start/signal
commands are delivered to Temporal exactly-once per occurrence under a stable
workflow id. These are the frozen contract types shared between the adapter,
the fan-out coordinator, and tests.
"""

from __future__ import annotations

import datetime
from typing import Literal

from pydantic import BaseModel

from contracts.v1.identifiers import PersonReference, ResourceReference
from contracts.v1.occurrence import MaterializationProvenance
from contracts.v1.plan import ScheduleIntent

#: Stable workflow id for one Recipient Occurrence (ADR 0027).
WORKFLOW_ID_PREFIX = "reminder.recipient-occurrence"

#: Command types recorded on the Work Outbox.
WorkCommandType = str  # "start" | "signal_cancel" | "signal_channel_event"

SignalName = Literal["cancel", "channel_event", "business_acknowledged", "escalate"]


class RecipientOccurrenceRef(BaseModel):
    """The stable, self-contained identity + inputs for one occurrence workflow.

    Carries everything the workflow needs to run deterministically without
    re-opening another App's database: opaque references + digests only.
    """

    occurrence_id: str
    reminder_key: str
    obligation_id: str
    subject: ResourceReference
    recipient: PersonReference
    schedule: ScheduleIntent


def workflow_id_for(occurrence_id: str) -> str:
    """Deterministic workflow id so repeated starts converge to one workflow."""
    return f"{WORKFLOW_ID_PREFIX}:{occurrence_id}"


class StartOccurrenceRequest(BaseModel):
    """A Work Outbox command: idempotently start one occurrence workflow.

    Enqueued atomically with the business state that created the occurrence; the
    adapter drains the outbox and starts the workflow under
    :func:`workflow_id_for`.
    """

    occurrence: RecipientOccurrenceRef
    fire_at_utc: datetime.datetime
    provenance: MaterializationProvenance
    completion_criterion: str = "provider_accepted"
    deadline_utc: datetime.datetime | None = None


class SignalOccurrenceRequest(BaseModel):
    """A durable, independently idempotent signal for one occurrence workflow."""

    command_id: str
    occurrence_id: str
    signal: SignalName
    payload: dict[str, object] = {}


class FanOutBatch(BaseModel):
    """A coordinated fan-out: N occurrence starts measured for start-skew."""

    batch_id: str
    requests: list[StartOccurrenceRequest]


class FanOutResult(BaseModel):
    """Per-batch fan-out outcome with coordinated start-skew measurement.

    ``start_skew`` is the wall-clock spread between the first and last workflow
    actually starting; a bounded skew proves the fan-out is coordinated rather
    than serially bottlenecked.
    """

    batch_id: str
    started: int
    skipped_already_running: int
    failed: int
    started_at: list[datetime.datetime]
    start_skew_ms: int
