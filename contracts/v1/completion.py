from __future__ import annotations

from typing import Literal

from contracts.v1.occurrence import RecipientOccurrenceState

#: Declared evidence threshold that determines whether an Occurrence achieved its
#: intended outcome (CONTEXT "Completion Criterion").
CompletionCriterion = Literal["provider_accepted", "delivered", "read", "business_acknowledgement"]

_SATISFYING: dict[CompletionCriterion, frozenset[RecipientOccurrenceState]] = {
    "provider_accepted": frozenset(
        {
            RecipientOccurrenceState.provider_accepted,
            RecipientOccurrenceState.delivered,
            RecipientOccurrenceState.read,
            RecipientOccurrenceState.satisfied,
        }
    ),
    "delivered": frozenset(
        {
            RecipientOccurrenceState.delivered,
            RecipientOccurrenceState.read,
            RecipientOccurrenceState.satisfied,
        }
    ),
    "read": frozenset({RecipientOccurrenceState.read, RecipientOccurrenceState.satisfied}),
    "business_acknowledgement": frozenset(),
}


def completion_satisfied(
    criterion: CompletionCriterion,
    state: RecipientOccurrenceState,
    has_business_ack: bool,
) -> bool:
    """A Business Acknowledgement always satisfies; otherwise the state must reach the
    declared evidence threshold."""
    if has_business_ack:
        return True
    return state in _SATISFYING[criterion]
