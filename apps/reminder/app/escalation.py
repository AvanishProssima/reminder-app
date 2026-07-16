"""Escalation as a linked Recipient Occurrence (ADR 0094).

A missed deadline evaluates the versioned Escalation Rule and creates a NEW occurrence
with its own identity, target, and lifecycle. The source occurrence is never mutated
beyond recording ``escalation_evaluated``; its delivery evidence and Effect Boundary
state are immutable history.
"""

from __future__ import annotations

from contracts.v1.escalation import EscalationRule
from contracts.v1.occurrence import (
    RecipientOccurrence,
    RecipientOccurrenceState,
)


class EscalationError(Exception):
    pass


def create_escalation_occurrence(
    source: RecipientOccurrence,
    rule: EscalationRule,
    *,
    escalation_id: str,
    obligation_id: str,
) -> tuple[RecipientOccurrence, RecipientOccurrence]:
    """Return (source_marked_evaluated, new_escalation_occurrence).

    The source is returned as an immutable updated copy in ``escalation_evaluated``;
    the caller persists it. The escalation occurrence is freshly ``planned`` and linked
    to the source via ``escalated_from``.
    """
    if source.state == RecipientOccurrenceState.satisfied:
        raise EscalationError("a satisfied occurrence cannot be escalated")
    if source.state == RecipientOccurrenceState.escalation_evaluated:
        raise EscalationError("occurrence has already been escalation-evaluated")

    marked_source = source.model_copy(
        update={
            "state": RecipientOccurrenceState.escalation_evaluated,
            "version": source.version + 1,
        }
    )
    escalation = RecipientOccurrence(
        id=escalation_id,
        reminder_key=source.reminder_key,
        obligation_id=obligation_id,
        state=RecipientOccurrenceState.planned,
        escalated_from=source.id,
    )
    return marked_source, escalation
