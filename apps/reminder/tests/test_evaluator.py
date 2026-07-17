from __future__ import annotations

import datetime
from unittest.mock import patch

from apps.reminder.app.catalog import (
    LOA_WARRANTY_EXPIRY_POLICY,
    PO_APPROVAL_PENDING_POLICY,
    TENDER_DUE_DATE_POLICY,
)
from apps.reminder.app.evaluator import EVALUATOR_RELEASE, evaluate
from contracts.v1.evidence import EvaluationEvidenceBundle, SubjectProjection
from contracts.v1.identifiers import PersonReference
from contracts.v1.policy import ReminderPolicy

_OBSERVED = datetime.datetime(2026, 7, 16, 8, 0, tzinfo=datetime.UTC)
_ASSEMBLED = datetime.datetime(2026, 7, 16, 9, 0, tzinfo=datetime.UTC)

# Pinned golden plan digests. Bump intentionally alongside EVALUATOR_RELEASE on any
# accepted logic change; an unexpected change here is a regression signal.
TENDER_GOLDEN_DIGEST = "sha256:f4d4c40fafc2b02b8f9d005670ded206ce668313f5b609be259ce3be226d970d"
PO_GOLDEN_DIGEST = "sha256:00e68d773115830a9e9054b53a6ce858f2fbe2c8188cbbc1ef8c8adf78ec249c"

TENDER_DUE_POLICY = TENDER_DUE_DATE_POLICY
PO_APPROVAL_POLICY = PO_APPROVAL_PENDING_POLICY


def _tender(
    resource_id: str,
    status: str,
    due: str,
    person: str = "person_javed",
) -> SubjectProjection:
    return SubjectProjection(
        installation_id="erp",
        resource_type="erp.tender/v1",
        resource_id=resource_id,
        source_version=7,
        observed_at=_OBSERVED,
        fields={"dueDate": due, "status": status},
        audience_refs=[PersonReference(installation_id="contact", resource_id=person)],
    )


def _po(
    resource_id: str,
    status: str,
    requested_at: str,
    person: str = "person_approver",
) -> SubjectProjection:
    return SubjectProjection(
        installation_id="erp",
        resource_type="erp.purchase-order/v1",
        resource_id=resource_id,
        source_version=4,
        observed_at=_OBSERVED,
        fields={"approvalRequestedAt": requested_at, "status": status},
        audience_refs=[PersonReference(installation_id="contact", resource_id=person)],
    )


def _loa(resource_id: str, status: str, warranty_end: str) -> SubjectProjection:
    return SubjectProjection(
        installation_id="erp",
        resource_type="erp.loa/v1",
        resource_id=resource_id,
        source_version=2,
        observed_at=_OBSERVED,
        fields={"warrantyEndDate": warranty_end, "status": status},
        audience_refs=[PersonReference(installation_id="contact", resource_id="person_owner")],
    )


def _bundle(policy: ReminderPolicy, subjects: list[SubjectProjection]) -> EvaluationEvidenceBundle:
    return EvaluationEvidenceBundle(
        policy_id=policy.policy_id,
        policy_version=policy.version,
        evaluator_release=EVALUATOR_RELEASE,
        assembled_at=_ASSEMBLED,
        subjects=subjects,
        provenance_digest="sha256:upstream-0",
    )


def test_tender_due_date_golden() -> None:
    bundle = _bundle(TENDER_DUE_POLICY, [_tender("tender_42", "ACTIVE", "2026-09-15")])
    result = evaluate(TENDER_DUE_POLICY, bundle)
    plan = result.plan

    assert [d.reminder_key for d in plan.desired] == ["tender:tender_42:due_date"]
    dr = plan.desired[0]
    assert dr.schedule.anchor_value == "2026-09-15"
    assert dr.schedule.offset_days == 7
    assert dr.schedule.direction == "before"
    assert dr.audience[0].resource_id == "person_javed"
    assert result.deficiencies == []
    assert plan.plan_digest == TENDER_GOLDEN_DIGEST


def test_tender_suppressed_subject_is_removed_not_desired() -> None:
    subjects = [
        _tender("tender_42", "ACTIVE", "2026-09-15"),
        _tender("t_99", "AWARDED", "2026-08-01"),
    ]
    result = evaluate(TENDER_DUE_POLICY, _bundle(TENDER_DUE_POLICY, subjects))

    assert [d.reminder_key for d in result.plan.desired] == ["tender:tender_42:due_date"]
    assert result.plan.removed == ["tender:t_99:due_date"]


def test_po_approval_pending_golden_uses_after_offset() -> None:
    bundle = _bundle(
        PO_APPROVAL_POLICY, [_po("po_1188", "PENDING_APPROVAL", "2026-08-01T10:00:00")]
    )
    result = evaluate(PO_APPROVAL_POLICY, bundle)
    plan = result.plan

    assert [d.reminder_key for d in plan.desired] == ["po:po_1188:approval_pending"]
    dr = plan.desired[0]
    assert dr.schedule.direction == "after"
    assert dr.schedule.offset_days == 1
    assert dr.schedule.anchor_value == "2026-08-01T10:00:00"
    assert dr.audience[0].resource_id == "person_approver"
    assert plan.plan_digest == PO_GOLDEN_DIGEST


def test_loa_warranty_expiry_is_data_only_and_existing_goldens_stay_pinned() -> None:
    policy = LOA_WARRANTY_EXPIRY_POLICY
    active = evaluate(policy, _bundle(policy, [_loa("loa-1", "ACTIVE", "2026-12-31")]))
    closed = evaluate(policy, _bundle(policy, [_loa("loa-2", "CLOSED", "2026-12-31")]))

    assert active.plan.desired[0].reminder_key == "loa:loa-1:warranty_expiry"
    assert active.plan.desired[0].schedule.offset_days == 30
    assert active.plan.desired[0].schedule.direction == "before"
    assert closed.plan.removed == ["loa:loa-2:warranty_expiry"]
    assert TENDER_GOLDEN_DIGEST == (
        "sha256:f4d4c40fafc2b02b8f9d005670ded206ce668313f5b609be259ce3be226d970d"
    )
    assert PO_GOLDEN_DIGEST == (
        "sha256:00e68d773115830a9e9054b53a6ce858f2fbe2c8188cbbc1ef8c8adf78ec249c"
    )


def test_missing_anchor_is_a_typed_deficiency() -> None:
    subject = SubjectProjection(
        installation_id="erp",
        resource_type="erp.tender/v1",
        resource_id="tender_z",
        source_version=1,
        observed_at=_OBSERVED,
        fields={"status": "ACTIVE"},
        audience_refs=[PersonReference(installation_id="contact", resource_id="person_javed")],
    )
    result = evaluate(TENDER_DUE_POLICY, _bundle(TENDER_DUE_POLICY, [subject]))

    assert result.plan.desired == []
    assert [d.code for d in result.deficiencies] == ["missing_anchor"]


def test_invalid_anchor_is_a_typed_deficiency() -> None:
    bundle = _bundle(TENDER_DUE_POLICY, [_tender("tender_z", "ACTIVE", "not-a-date")])
    result = evaluate(TENDER_DUE_POLICY, bundle)

    assert [d.code for d in result.deficiencies] == ["invalid_anchor"]


def test_empty_audience_is_a_typed_deficiency() -> None:
    subject = _tender("tender_z", "ACTIVE", "2026-09-15")
    subject.audience_refs = []
    result = evaluate(TENDER_DUE_POLICY, _bundle(TENDER_DUE_POLICY, [subject]))

    assert [d.code for d in result.deficiencies] == ["empty_audience"]


def test_determinism_same_inputs_yield_same_plan_digest() -> None:
    bundle = _bundle(TENDER_DUE_POLICY, [_tender("tender_42", "ACTIVE", "2026-09-15")])
    a = evaluate(TENDER_DUE_POLICY, bundle).plan
    b = evaluate(TENDER_DUE_POLICY, bundle).plan

    assert a.plan_digest == b.plan_digest
    assert a.model_dump(mode="json") == b.model_dump(mode="json")


def test_plan_digest_is_independent_of_subject_order() -> None:
    s1 = _tender("tender_a", "ACTIVE", "2026-09-15")
    s2 = _tender("tender_b", "ACTIVE", "2026-09-20")
    forward = evaluate(TENDER_DUE_POLICY, _bundle(TENDER_DUE_POLICY, [s1, s2])).plan.plan_digest
    reverse = evaluate(TENDER_DUE_POLICY, _bundle(TENDER_DUE_POLICY, [s2, s1])).plan.plan_digest

    assert forward == reverse


def test_evidence_change_changes_plan_digest() -> None:
    base = evaluate(
        TENDER_DUE_POLICY,
        _bundle(TENDER_DUE_POLICY, [_tender("tender_42", "ACTIVE", "2026-09-15")]),
    ).plan.plan_digest
    moved = evaluate(
        TENDER_DUE_POLICY,
        _bundle(TENDER_DUE_POLICY, [_tender("tender_42", "ACTIVE", "2026-10-15")]),
    ).plan.plan_digest

    assert base != moved


def test_evaluate_is_io_free() -> None:
    def _deny_open(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("evaluate must not touch the filesystem")

    def _deny_socket(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("evaluate must not open a socket")

    with patch("builtins.open", _deny_open), patch("socket.socket", _deny_socket):
        result = evaluate(
            TENDER_DUE_POLICY,
            _bundle(TENDER_DUE_POLICY, [_tender("tender_42", "ACTIVE", "2026-09-15")]),
        )

    assert result.plan.desired
