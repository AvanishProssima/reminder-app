from __future__ import annotations

import datetime

import pytest

from apps.reminder.app import occurrence as occ
from contracts.v1.occurrence import (
    EffectBoundaryConflict,
    MaterializationProvenance,
    OccurrenceTransitionError,
    RecipientOccurrence,
    RecipientOccurrenceState,
)

FIRE = datetime.datetime(2026, 9, 8, 3, 30, tzinfo=datetime.UTC)
BOUNDARY = datetime.datetime(2026, 9, 8, 3, 30, 5, tzinfo=datetime.UTC)


def _occ() -> RecipientOccurrence:
    return RecipientOccurrence(
        id="ro_1", reminder_key="tender:t_1:due_date", obligation_id="ob_1"
    )


def _prov() -> MaterializationProvenance:
    return MaterializationProvenance(
        rule_version="r/v1",
        source_resource_version=7,
        observed_anchor="2026-09-15",
        tz_database_version="2026a",
    )


def _to_ready(o: RecipientOccurrence) -> RecipientOccurrence:
    occ.schedule_occurrence(o, FIRE, _prov())
    occ.begin_revalidation(o)
    return occ.mark_ready(o)


def test_lifecycle_happy_path() -> None:
    o = _occ()
    occ.schedule_occurrence(o, FIRE, _prov())
    assert o.state == RecipientOccurrenceState.scheduled

    occ.begin_revalidation(o)
    occ.mark_ready(o)
    occ.begin_delivery(o, "intent-1", "inv-1", BOUNDARY)
    assert o.state == RecipientOccurrenceState.effect_releasing
    assert o.effect_boundary_at == BOUNDARY
    assert o.rendered_intent_digest == "intent-1"

    occ.mark_delivery_pending(o)
    occ.apply_provider_outcome(o, "delivered")
    assert o.state == RecipientOccurrenceState.delivered

    occ.satisfy(o)
    assert o.state == RecipientOccurrenceState.satisfied


def test_begin_delivery_is_idempotent_for_same_intent_and_invocation() -> None:
    o = _to_ready(_occ())
    occ.begin_delivery(o, "intent-1", "inv-1", BOUNDARY)
    version_before = o.version
    occ.begin_delivery(o, "intent-1", "inv-1", BOUNDARY)  # exact replay
    assert o.version == version_before  # no state change, no version bump


def test_begin_delivery_conflicts_on_different_intent_or_invocation() -> None:
    o = _to_ready(_occ())
    occ.begin_delivery(o, "intent-1", "inv-1", BOUNDARY)
    with pytest.raises(EffectBoundaryConflict):
        occ.begin_delivery(o, "intent-2", "inv-1", BOUNDARY)
    with pytest.raises(EffectBoundaryConflict):
        occ.begin_delivery(o, "intent-1", "inv-2", BOUNDARY)


def test_cancel_allowed_pre_boundary_blocked_post_boundary() -> None:
    pre = _occ()
    occ.schedule_occurrence(pre, FIRE, _prov())
    occ.cancel(pre)
    assert pre.state == RecipientOccurrenceState.cancelled

    post = _to_ready(_occ())
    occ.begin_delivery(post, "intent-1", "inv-1", BOUNDARY)
    with pytest.raises(OccurrenceTransitionError):
        occ.cancel(post)


def test_reschedule_pre_boundary_only() -> None:
    o = _occ()
    occ.schedule_occurrence(o, FIRE, _prov())
    new_fire = datetime.datetime(2026, 9, 9, 3, 30, tzinfo=datetime.UTC)
    occ.reschedule(o, new_fire, _prov())
    assert o.fire_at_utc == new_fire
    assert o.state == RecipientOccurrenceState.scheduled

    post = _to_ready(_occ())
    occ.begin_delivery(post, "intent-1", "inv-1", BOUNDARY)
    with pytest.raises(OccurrenceTransitionError):
        occ.reschedule(post, new_fire, _prov())


def test_illegal_transition_raises() -> None:
    o = _occ()
    with pytest.raises(OccurrenceTransitionError):
        occ.mark_ready(o)  # planned -> ready is illegal


def test_satisfy_requires_provider_evidence() -> None:
    o = _to_ready(_occ())
    with pytest.raises(OccurrenceTransitionError):
        occ.satisfy(o)


# -- progress_evidence (post-send Channel Message Events) -------------------- #


def _to_evidence(state: RecipientOccurrenceState) -> RecipientOccurrence:
    o = _to_ready(_occ())
    occ.begin_delivery(o, "intent-1", "inv-1", BOUNDARY)
    occ.mark_delivery_pending(o)
    return occ.apply_provider_outcome(o, state)  # type: ignore[arg-type]


def test_progress_evidence_advances_forward() -> None:
    o = _to_evidence(RecipientOccurrenceState.provider_accepted)
    occ.progress_evidence(o, "delivered")
    assert o.state == RecipientOccurrenceState.delivered
    occ.progress_evidence(o, "read")
    assert o.state == RecipientOccurrenceState.read


def test_progress_evidence_duplicate_is_idempotent_noop() -> None:
    o = _to_evidence(RecipientOccurrenceState.delivered)
    version_before = o.version
    occ.progress_evidence(o, "delivered")  # same-rank duplicate
    assert o.state == RecipientOccurrenceState.delivered
    assert o.version == version_before  # no version bump


def test_progress_evidence_rejects_backward_move() -> None:
    o = _to_evidence(RecipientOccurrenceState.read)
    with pytest.raises(OccurrenceTransitionError):
        occ.progress_evidence(o, "delivered")  # cannot regress


def test_progress_evidence_failed_allowed_from_evidence_state() -> None:
    o = _to_evidence(RecipientOccurrenceState.delivered)
    occ.progress_evidence(o, "failed")
    assert o.state == RecipientOccurrenceState.failed


def test_progress_evidence_resolves_from_indeterminate() -> None:
    # Indeterminate is reached from effect_releasing (send crashed before the
    # provider returned); a later reconcile resolves it forward to evidence.
    o = _to_ready(_occ())
    occ.begin_delivery(o, "intent-1", "inv-1", BOUNDARY)
    occ.mark_indeterminate(o)
    assert o.state == RecipientOccurrenceState.indeterminate
    occ.progress_evidence(o, "delivered")  # indeterminate -> resolved forward
    assert o.state == RecipientOccurrenceState.delivered


def test_progress_evidence_requires_prior_evidence() -> None:
    o = _to_ready(_occ())  # state == ready (pre-evidence)
    with pytest.raises(OccurrenceTransitionError):
        occ.progress_evidence(o, "delivered")
