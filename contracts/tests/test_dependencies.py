from __future__ import annotations

import datetime

import pytest
from pydantic import ValidationError

from contracts.v1.dependencies import (
    ERPProjectionReadRequest,
    EventEnvelope,
    GatewayTokenClaims,
)
from contracts.v1.identifiers import ResourceReference

NOW = datetime.datetime(2026, 7, 18, 9, 0, tzinfo=datetime.UTC)
SUBJECT = ResourceReference(
    installation_id="erp-installation-a",
    resource_type="erp.purchase-order/v1",
    resource_id="po-17",
)


def test_fingerprinted_request_has_stable_canonical_fingerprint() -> None:
    request = ERPProjectionReadRequest(
        request_id="read-1",
        request_fingerprint="",
        subject=SUBJECT,
        required_fields=("status", "approvalRequestedAt"),
        logical_time=NOW,
        maximum_age_seconds=60,
    )
    fingerprint = request.expected_fingerprint()
    valid = request.model_copy(update={"request_fingerprint": fingerprint})
    assert valid.fingerprint_is_valid()
    assert fingerprint == request.expected_fingerprint()


def test_dependency_contracts_are_frozen_and_reject_extra_fields() -> None:
    claims = GatewayTokenClaims(
        issuer="gateway",
        audience="app://reminder",
        installation_id="reminder-installation-a",
        capabilities=("reminder.evaluate/v1",),
        issued_at=NOW,
        expires_at=NOW + datetime.timedelta(minutes=5),
    )
    with pytest.raises(ValidationError):
        claims.audience = "app://other"
    with pytest.raises(ValidationError):
        EventEnvelope.model_validate(
            {
                "event_id": "event-1",
                "event_type": "erp.po.pending",
                "aggregate": SUBJECT,
                "aggregate_version": 3,
                "occurred_at": NOW,
                "published_at": NOW,
                "payload_evidence_digest": "sha256:evidence",
                "message_body": "forbidden",
            }
        )


def test_event_digest_includes_full_opaque_aggregate_reference() -> None:
    first = EventEnvelope(
        event_id="event-1",
        event_type="erp.po.pending",
        aggregate=SUBJECT,
        aggregate_version=3,
        occurred_at=NOW,
        published_at=NOW,
        payload_evidence_digest="sha256:evidence",
    )
    other_installation = first.model_copy(
        update={
            "aggregate": SUBJECT.model_copy(update={"installation_id": "erp-installation-b"})
        }
    )
    assert first.content_digest() != other_installation.content_digest()
