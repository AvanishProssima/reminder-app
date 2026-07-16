from __future__ import annotations

import datetime

import pytest

from apps.reminder.app.escalation import EscalationError, create_escalation_occurrence
from contracts.v1.escalation import EscalationRule
from contracts.v1.identifiers import PersonReference
from contracts.v1.occurrence import RecipientOccurrence, RecipientOccurrenceState

_FIRE = datetime.datetime(2026, 9, 8, 3, 30, tzinfo=datetime.UTC)
_BOUNDARY = datetime.datetime(2026, 9, 8, 3, 30, 5, tzinfo=datetime.UTC)

_RULE = EscalationRule(
    rule_id="esc-1",
    version=1,
    target=PersonReference(installation_id="contact", resource_id="manager_x"),
)


def _source(
    state: RecipientOccurrenceState = RecipientOccurrenceState.delivered,
) -> RecipientOccurrence:
    return RecipientOccurrence(
        id="ro_1",
        reminder_key="tender:t_1:due_date",
        obligation_id="ob_1",
        state=state,
        fire_at_utc=_FIRE,
        rendered_intent_digest="intent-1",
        delivery_invocation_id="inv-1",
        effect_boundary_at=_BOUNDARY,
        version=5,
    )


def test_escalation_creates_new_linked_occurrence_without_mutating_source_history() -> None:
    source = _source()
    marked, escalation = create_escalation_occurrence(
        source, _RULE, escalation_id="ro_2", obligation_id="ob_2"
    )

    assert marked.id == source.id
    assert marked.state == RecipientOccurrenceState.escalation_evaluated
    assert marked.rendered_intent_digest == "intent-1"  # delivery evidence untouched
    assert marked.version == 6

    assert escalation.id == "ro_2"
    assert escalation.state == RecipientOccurrenceState.planned
    assert escalation.escalated_from == "ro_1"
    assert escalation.obligation_id == "ob_2"

    # the input occurrence is not mutated in place
    assert source.state == RecipientOccurrenceState.delivered


def test_cannot_escalate_a_satisfied_occurrence() -> None:
    with pytest.raises(EscalationError):
        create_escalation_occurrence(
            _source(RecipientOccurrenceState.satisfied),
            _RULE,
            escalation_id="ro_2",
            obligation_id="ob_2",
        )
