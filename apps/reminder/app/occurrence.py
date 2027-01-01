"""Recipient Occurrence lifecycle state machine (DOMAIN_MODEL §Occurrence lifecycle, ADR 0092).

Enforces the accepted transition table and the Occurrence Effect Boundary: the
``ready -> effect_releasing`` transition is the point of no return. Once crossed it is
idempotent only for the same Rendered Message Intent digest and delivery invocation
identity; any other retry is rejected as a conflict. Reschedule/suppress/cancel are
permitted only while the occurrence remains pre-boundary.
"""

from __future__ import annotations

import datetime
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from apps.reminder.app.audit import append_outbox
from apps.reminder.app.database.models import Occurrence
from contracts.v1.occurrence import (
    EVIDENCE_STATES,
    PRE_BOUNDARY_STATES,
    EffectBoundaryConflict,
    MaterializationProvenance,
    OccurrenceTransitionError,
    RecipientOccurrence,
    RecipientOccurrenceState,
)

ProviderOutcome = Literal["provider_accepted", "delivered", "read", "failed"]

#: Stable Temporal workflow identity derived from the occurrence (ADR 0027).
WORKFLOW_ID_PREFIX = "recipient-occurrence-"


def workflow_id_for(occurrence_id: str) -> str:
    return f"{WORKFLOW_ID_PREFIX}{occurrence_id}"


def occurrence_event_payload(occurrence: Occurrence) -> dict[str, Any]:
    """The body of a Recipient Occurrence Lifecycle Event (references only, ADR 0029)."""
    return {
        "occurrence_id": occurrence.id,
        "reminder_key": occurrence.reminder_key,
        "person_ref": {
            "installation_id": occurrence.person_installation_id,
            "resource_id": occurrence.person_resource_id,
        },
        "fire_at_utc": occurrence.fire_at_utc.isoformat() if occurrence.fire_at_utc else None,
        "occurrence_version": occurrence.version,
        "schedule_version": occurrence.schedule_version,
        "workflow_id": workflow_id_for(occurrence.id),
    }
#: Forward-only ranking of provider-evidence states. A duplicate (equal-rank)
#: event is an idempotent no-op; a lower-rank event is rejected so evidence can
#: never move backwards (e.g. a ``read`` cannot regress to ``delivered``).
_EVIDENCE_RANK: dict[RecipientOccurrenceState, int] = {
    RecipientOccurrenceState.indeterminate: 0,
    RecipientOccurrenceState.provider_accepted: 1,
    RecipientOccurrenceState.delivered: 2,
    RecipientOccurrenceState.read: 3,
}


def _require(occ: RecipientOccurrence, *allowed: RecipientOccurrenceState) -> None:
    if occ.state not in allowed:
        raise OccurrenceTransitionError(
            f"illegal transition from {occ.state.value} (allowed: {[s.value for s in allowed]})"
        )


def _guard_pre_boundary(occ: RecipientOccurrence) -> None:
    if occ.state not in PRE_BOUNDARY_STATES:
        raise OccurrenceTransitionError(
            f"occurrence crossed the Effect Boundary (state={occ.state.value}); "
            "cannot reschedule, suppress, or cancel — use a Correction Occurrence"
        )


def schedule_occurrence(
    occ: RecipientOccurrence,
    fire_at_utc: datetime.datetime,
    provenance: MaterializationProvenance,
) -> RecipientOccurrence:
    """planned -> scheduled: freeze the materialized UTC instant and provenance."""
    _require(occ, RecipientOccurrenceState.planned)
    occ.fire_at_utc = fire_at_utc
    occ.materialization = provenance
    occ.state = RecipientOccurrenceState.scheduled
    occ.version += 1
    return occ


def reschedule(
    occ: RecipientOccurrence,
    fire_at_utc: datetime.datetime,
    provenance: MaterializationProvenance,
) -> RecipientOccurrence:
    """Re-materialize a pre-boundary occurrence onto a new fire instant (ADR 0092)."""
    _guard_pre_boundary(occ)
    occ.fire_at_utc = fire_at_utc
    occ.materialization = provenance
    occ.state = RecipientOccurrenceState.scheduled
    occ.version += 1
    return occ


def begin_revalidation(occ: RecipientOccurrence) -> RecipientOccurrence:
    _require(occ, RecipientOccurrenceState.scheduled)
    occ.state = RecipientOccurrenceState.revalidating
    occ.version += 1
    return occ


def mark_ready(occ: RecipientOccurrence) -> RecipientOccurrence:
    _require(occ, RecipientOccurrenceState.revalidating)
    occ.state = RecipientOccurrenceState.ready
    occ.version += 1
    return occ


def begin_delivery(
    occ: RecipientOccurrence,
    intent_digest: str,
    invocation_id: str,
    boundary_at: datetime.datetime,
) -> RecipientOccurrence:
    """ready -> effect_releasing. THE OCCURRENCE EFFECT BOUNDARY.

    Idempotent for the same intent digest + invocation identity; a different retry is a
    conflict. A crash after the boundary cannot restore a prior state.
    """
    if occ.effect_boundary_at is not None:
        if (
            occ.rendered_intent_digest == intent_digest
            and occ.delivery_invocation_id == invocation_id
        ):
            return occ
        raise EffectBoundaryConflict(
            "Effect Boundary already crossed with a different intent digest or invocation id"
        )
    _require(occ, RecipientOccurrenceState.ready)
    occ.rendered_intent_digest = intent_digest
    occ.delivery_invocation_id = invocation_id
    occ.effect_boundary_at = boundary_at
    occ.state = RecipientOccurrenceState.effect_releasing
    occ.version += 1
    return occ


def mark_delivery_pending(occ: RecipientOccurrence) -> RecipientOccurrence:
    _require(occ, RecipientOccurrenceState.effect_releasing)
    occ.state = RecipientOccurrenceState.delivery_pending
    occ.version += 1
    return occ


def mark_indeterminate(occ: RecipientOccurrence) -> RecipientOccurrence:
    _require(
        occ,
        RecipientOccurrenceState.effect_releasing,
        RecipientOccurrenceState.delivery_pending,
    )
    occ.state = RecipientOccurrenceState.indeterminate
    occ.version += 1
    return occ


def apply_provider_outcome(
    occ: RecipientOccurrence, outcome: ProviderOutcome
) -> RecipientOccurrence:
    _require(occ, RecipientOccurrenceState.delivery_pending)
    occ.state = RecipientOccurrenceState(outcome)
    occ.version += 1
    return occ


def progress_evidence(
    occ: RecipientOccurrence, outcome: ProviderOutcome
) -> RecipientOccurrence:
    """Apply a subsequent Channel Message Event from an evidence state.

    Idempotent for a duplicate (equal-rank) event; rejects a backward move. A
    ``failed`` event is allowed from any evidence state (including
    ``indeterminate``); otherwise the occurrence must already hold provider
    evidence (ADR 0092 — evidence is append-only and never regresses).
    """
    if outcome == "failed":
        if occ.state not in EVIDENCE_STATES:
            raise OccurrenceTransitionError(
                f"failure evidence requires a prior evidence state (state={occ.state.value})"
            )
        occ.state = RecipientOccurrenceState.failed
        occ.version += 1
        return occ

    if occ.state not in EVIDENCE_STATES:
        raise OccurrenceTransitionError(
            f"channel event requires a prior evidence state (state={occ.state.value})"
        )
    current_rank = _EVIDENCE_RANK[occ.state]
    target_rank = _EVIDENCE_RANK[RecipientOccurrenceState(outcome)]
    if target_rank < current_rank:
        raise OccurrenceTransitionError(
            f"evidence cannot regress from {occ.state.value} to {outcome}"
        )
    if target_rank == current_rank:
        return occ  # duplicate event: idempotent no-op
    occ.state = RecipientOccurrenceState(outcome)
    occ.version += 1
    return occ


def satisfy(occ: RecipientOccurrence) -> RecipientOccurrence:
    if occ.state not in EVIDENCE_STATES:
        raise OccurrenceTransitionError(
            f"satisfaction requires provider evidence (state={occ.state.value})"
        )
    occ.state = RecipientOccurrenceState.satisfied
    occ.version += 1
    return occ


def cancel(occ: RecipientOccurrence) -> RecipientOccurrence:
    _guard_pre_boundary(occ)
    occ.state = RecipientOccurrenceState.cancelled
    occ.version += 1
    return occ


def suppress(occ: RecipientOccurrence) -> RecipientOccurrence:
    _guard_pre_boundary(occ)
    occ.state = RecipientOccurrenceState.suppressed
    occ.version += 1
    return occ


async def cancel_occurrence(session: AsyncSession, occurrence: Occurrence) -> Occurrence:
    """Cancel a pre-boundary occurrence and stage its Lifecycle Event (ADR 0092).

    Caller owns the transaction. Past the Effect Boundary the state machine refuses.
    """
    if occurrence.state not in PRE_BOUNDARY_STATES:
        raise OccurrenceTransitionError(
            f"occurrence {occurrence.id} crossed the Effect Boundary (state={occurrence.state}); "
            "cannot be cancelled by policy change"
        )
    occurrence.state = RecipientOccurrenceState.cancelled.value
    occurrence.version += 1
    await append_outbox(
        session,
        aggregate_type="recipient_occurrence",
        aggregate_id=occurrence.id,
        event_type="reminder.recipient-occurrence.cancelled/v1",
        payload=occurrence_event_payload(occurrence),
        version=occurrence.version,
    )
    return occurrence
