from __future__ import annotations

import pytest
from pydantic import ValidationError

from apps.reminder.app.catalog import (
    LOA_WARRANTY_EXPIRY_BINDING,
    LOA_WARRANTY_EXPIRY_RELEASE,
    PO_APPROVAL_PENDING_BINDING,
    PO_APPROVAL_PENDING_RELEASE,
    TENDER_DUE_DATE_BINDING,
    TENDER_DUE_DATE_RELEASE,
)
from contracts.v1.canonical import canonical_bytes, digest
from contracts.v1.release import EventTransitionTrigger, FieldScheduleTrigger

PO_RELEASE_DIGEST = "sha256:2bd06eec7ed1fa91f28d1e271a27ca84e3828704fcd3e21a79f1e7b822be474f"
TENDER_RELEASE_DIGEST = "sha256:c7f6ae903c296ee630ce1b9acfe328e71fd44cad753888b6db0c92456e3c0e42"
PO_BINDING_DIGEST = "sha256:126d8ff67d7b54945cbe11cce5aa0bea603899d3e0fd62c9a95115728b308ceb"
TENDER_BINDING_DIGEST = "sha256:722012ea7d2e7551c565014f47c64058623992da825a84c69090fd26d07bdd58"
LOA_RELEASE_DIGEST = "sha256:b607123205d9fd29c531dbb4a5c315922fb4997f65f77e8a588732da79b517bd"
LOA_BINDING_DIGEST = "sha256:60b002d0d757f858a95b9adc6a5ed94d8abca7a706cb7ab1c4b01c5f763be65a"


def test_catalog_release_and_binding_bytes_are_canonical_and_pinned() -> None:
    pinned = (
        (PO_APPROVAL_PENDING_RELEASE, PO_RELEASE_DIGEST),
        (TENDER_DUE_DATE_RELEASE, TENDER_RELEASE_DIGEST),
        (PO_APPROVAL_PENDING_BINDING, PO_BINDING_DIGEST),
        (TENDER_DUE_DATE_BINDING, TENDER_BINDING_DIGEST),
        (LOA_WARRANTY_EXPIRY_RELEASE, LOA_RELEASE_DIGEST),
        (LOA_WARRANTY_EXPIRY_BINDING, LOA_BINDING_DIGEST),
    )
    for artifact, expected_digest in pinned:
        payload = artifact.model_dump(mode="json")
        assert artifact.canonical_bytes() == canonical_bytes(payload)
        assert artifact.content_digest() == digest(payload) == expected_digest


def test_catalog_binds_production_po_and_tender_triggers() -> None:
    po_trigger = PO_APPROVAL_PENDING_BINDING.trigger
    assert isinstance(po_trigger, EventTransitionTrigger)
    assert (po_trigger.status_field, po_trigger.to_value) == ("status", "PENDING_APPROVAL")
    assert (po_trigger.anchor_field, po_trigger.sla_days, po_trigger.direction) == (
        "approvalRequestedAt",
        1,
        "after",
    )

    tender_trigger = TENDER_DUE_DATE_BINDING.trigger
    assert isinstance(tender_trigger, FieldScheduleTrigger)
    assert (tender_trigger.anchor_field, tender_trigger.offset_days) == ("dueDate", 7)
    assert (tender_trigger.fire_local_time, tender_trigger.timezone) == ("09:00", "Asia/Kolkata")
    assert tender_trigger.business_calendar_ref.resource_type == "erp.business-calendar/v1"


def test_release_references_all_required_approved_artifacts() -> None:
    for release in (
        PO_APPROVAL_PENDING_RELEASE,
        TENDER_DUE_DATE_RELEASE,
        LOA_WARRANTY_EXPIRY_RELEASE,
    ):
        assert release.message_template_ref.kind == "message_template"
        assert release.effect_envelope_ref.kind == "effect_envelope"
        assert release.explicit_acknowledgement_ref.kind == "explicit_acknowledgement"
        assert release.suppression_rules_ref.kind == "suppression_rules"
        assert release.escalation_rules_ref.kind == "escalation_rules"
        assert release.explicit_acknowledgement_ref.artifact_id == (
            "reminder.explicit-business-ack"
        )


def test_release_graph_is_immutable() -> None:
    with pytest.raises(ValidationError):
        TENDER_DUE_DATE_RELEASE.policy_id = "changed"
    with pytest.raises(ValidationError):
        TENDER_DUE_DATE_RELEASE.evaluator_policy.suppressions[0].field = "changed"
