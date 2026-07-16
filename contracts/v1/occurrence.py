from __future__ import annotations

import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel

from contracts.v1.identifiers import ResourceReference


class RecipientOccurrenceState(StrEnum):
    planned = "planned"
    scheduled = "scheduled"
    revalidating = "revalidating"
    ready = "ready"
    effect_releasing = "effect_releasing"
    delivery_pending = "delivery_pending"
    provider_accepted = "provider_accepted"
    delivered = "delivered"
    read = "read"
    failed = "failed"
    satisfied = "satisfied"
    suppressed = "suppressed"
    cancelled = "cancelled"
    indeterminate = "indeterminate"
    escalation_evaluated = "escalation_evaluated"


#: States before the Effect Boundary. Only these may be rescheduled or replaced (ADR 0092).
PRE_BOUNDARY_STATES = frozenset(
    {
        RecipientOccurrenceState.planned,
        RecipientOccurrenceState.scheduled,
        RecipientOccurrenceState.revalidating,
        RecipientOccurrenceState.ready,
    }
)

#: States reached after normalized provider evidence, from which satisfaction may be derived.
EVIDENCE_STATES = frozenset(
    {
        RecipientOccurrenceState.provider_accepted,
        RecipientOccurrenceState.delivered,
        RecipientOccurrenceState.read,
        RecipientOccurrenceState.indeterminate,
    }
)

DstDecision = Literal["none", "gap_forward_skip", "overlap_first"]
CalendarAdjustment = Literal["none", "shifted_to_working_day"]


class MaterializationProvenance(BaseModel):
    """Deterministic record of how a fire instant was derived (ADR 0091)."""

    rule_version: str
    source_resource_version: int
    observed_anchor: str
    calendar_ref: ResourceReference | None = None
    calendar_version: str = "none"
    tz_database_version: str
    dst_decision: DstDecision = "none"
    calendar_adjustment: CalendarAdjustment = "none"


class MaterializedFire(BaseModel):
    fire_at_utc: datetime.datetime
    provenance: MaterializationProvenance


class RecipientOccurrence(BaseModel):
    """The independently scheduled, tracked part of one Reminder Occurrence (ADR 0026/0030)."""

    id: str
    reminder_key: str
    obligation_id: str
    state: RecipientOccurrenceState = RecipientOccurrenceState.planned
    fire_at_utc: datetime.datetime | None = None
    materialization: MaterializationProvenance | None = None
    rendered_intent_digest: str | None = None
    delivery_invocation_id: str | None = None
    effect_boundary_at: datetime.datetime | None = None
    escalated_from: str | None = None
    version: int = 1


class OccurrenceTransitionError(Exception):
    """An illegal lifecycle transition was attempted."""


class EffectBoundaryConflict(Exception):
    """The Effect Boundary was already crossed with a different intent/invocation (ADR 0092)."""
