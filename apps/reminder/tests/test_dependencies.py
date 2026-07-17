from __future__ import annotations

import datetime
from typing import Any, TypeVar

import pytest

from apps.reminder.app.catalog import PO_APPROVAL_PENDING_RELEASE
from apps.reminder.app.dependencies import (
    EvidenceAssembler,
    FakeContact,
    FakeERP,
    FakeEventBackbone,
    FakeEvidenceStore,
    FakeGatewayHarness,
    FakeWhatsApp,
)
from contracts.v1.acknowledgement import AcknowledgementIdentityProof
from contracts.v1.dependencies import (
    AssembleEvidenceRequest,
    ContactAudienceRequest,
    ContactChannelEligibilityRequest,
    ContactIdentityProofRequest,
    DependencyFailure,
    ERPLiveRevalidationRequest,
    ERPProjectionEvidence,
    ERPProjectionReadRequest,
    EventEnvelope,
    EventPublishRequest,
    EvidenceStoreGetRequest,
    EvidenceStorePutRequest,
    FingerprintedRequest,
    GatewayInvocationRequest,
    GatewayTokenClaims,
    WhatsAppExplicitActionRequest,
    WhatsAppNormalizeEventRequest,
    WhatsAppPrepareRequest,
    WhatsAppReconcileRequest,
    WhatsAppSendRequest,
)
from contracts.v1.identifiers import PersonReference, ResourceReference

NOW = datetime.datetime(2026, 7, 18, 9, 0, tzinfo=datetime.UTC)
SUBJECT = ResourceReference(
    installation_id="erp-installation-a",
    resource_type="erp.purchase-order/v1",
    resource_id="po-17",
)
PERSON = PersonReference(installation_id="contact-installation-a", resource_id="person-4")
RequestT = TypeVar("RequestT", bound=FingerprintedRequest)


def _request(model: type[RequestT], **values: Any) -> RequestT:
    request = model(request_fingerprint="", **values)
    return request.model_copy(update={"request_fingerprint": request.expected_fingerprint()})


def _projection(
    *, subject: ResourceReference = SUBJECT, observed_at: datetime.datetime = NOW
) -> ERPProjectionEvidence:
    return ERPProjectionEvidence(
        subject=subject,
        source_version=8,
        observed_at=observed_at,
        projection_digest="sha256:erp-projection-8",
    )


@pytest.mark.asyncio
async def test_erp_projection_and_revalidation_are_deterministic_and_fully_keyed() -> None:
    erp = FakeERP()
    erp.add_projection(_projection(), eligible=True)
    same_id_other_installation = SUBJECT.model_copy(
        update={"installation_id": "erp-installation-b"}
    )
    erp.add_projection(
        _projection(subject=same_id_other_installation).model_copy(
            update={"projection_digest": "sha256:other-installation"}
        ),
        eligible=False,
    )
    read = _request(
        ERPProjectionReadRequest,
        request_id="erp-read-1",
        subject=SUBJECT,
        required_fields=("status", "approvalRequestedAt"),
        logical_time=NOW,
        maximum_age_seconds=60,
    )
    first = await erp.read_projection(read)
    replay = await erp.read_projection(read)
    assert first == replay
    assert first.evidence and first.evidence.projection_digest == "sha256:erp-projection-8"

    revalidation = await erp.revalidate(
        _request(
            ERPLiveRevalidationRequest,
            request_id="erp-revalidate-1",
            subject=SUBJECT,
            expected_source_version=8,
            schedule_digest="sha256:schedule",
            logical_time=NOW,
        )
    )
    assert revalidation.eligible is True
    assert revalidation.observed_at == NOW


@pytest.mark.asyncio
async def test_erp_returns_typed_missing_stale_unavailable_and_fingerprint_outcomes() -> None:
    erp = FakeERP()
    stale_subject = SUBJECT.model_copy(update={"resource_id": "po-stale"})
    erp.add_projection(
        _projection(subject=stale_subject, observed_at=NOW - datetime.timedelta(days=1))
    )
    missing = await erp.read_projection(
        _request(
            ERPProjectionReadRequest,
            request_id="missing",
            subject=SUBJECT,
            required_fields=("status",),
            logical_time=NOW,
            maximum_age_seconds=60,
        )
    )
    stale = await erp.read_projection(
        _request(
            ERPProjectionReadRequest,
            request_id="stale",
            subject=stale_subject,
            required_fields=("status",),
            logical_time=NOW,
            maximum_age_seconds=60,
        )
    )
    erp.fail(
        "projection",
        stale_subject,
        DependencyFailure(
            code="unavailable", dependency="erp", reason="projection_unavailable", retryable=True
        ),
    )
    unavailable = await erp.read_projection(
        _request(
            ERPProjectionReadRequest,
            request_id="unavailable",
            subject=stale_subject,
            required_fields=("status",),
            logical_time=NOW,
            maximum_age_seconds=60,
        )
    )
    invalid_request = ERPProjectionReadRequest(
        request_id="invalid",
        request_fingerprint="sha256:not-the-request",
        subject=SUBJECT,
        required_fields=("status",),
        logical_time=NOW,
        maximum_age_seconds=60,
    )
    invalid = await erp.read_projection(invalid_request)
    failures = [missing.failure, stale.failure, unavailable.failure, invalid.failure]
    assert all(failure is not None for failure in failures)
    assert [failure.code for failure in failures if failure is not None] == [
        "missing",
        "stale",
        "unavailable",
        "invalid",
    ]


@pytest.mark.asyncio
async def test_contact_resolves_audience_eligibility_and_verified_identity() -> None:
    contact = FakeContact()
    contact.add_audience(
        SUBJECT,
        (PERSON,),
        source_version=5,
        observed_at=NOW,
        selector_digest="sha256:approvers",
    )
    contact.set_eligible(PERSON, True)
    proof = AcknowledgementIdentityProof(
        person=PERSON, is_delegate=False, proof_digest="sha256:identity-proof"
    )
    contact.add_identity("provider-identity-opaque", proof)
    audience = await contact.resolve_audience(
        _request(
            ContactAudienceRequest,
            request_id="audience-1",
            subject=SUBJECT,
            selector_digest="sha256:approvers",
            logical_time=NOW,
            maximum_age_seconds=60,
        )
    )
    eligibility = await contact.check_channel(
        _request(
            ContactChannelEligibilityRequest,
            request_id="eligibility-1",
            person=PERSON,
            occurrence_id="occurrence-1",
            logical_time=NOW,
        )
    )
    identity = await contact.prove_identity(
        _request(
            ContactIdentityProofRequest,
            request_id="identity-1",
            provider_identity_ref="provider-identity-opaque",
            occurrence_id="occurrence-1",
            logical_time=NOW,
        )
    )
    assert audience.people == (PERSON,)
    assert eligibility.eligible and eligibility.address_grant_ref
    assert eligibility.address_grant_ref.startswith("grant:sha256:")
    assert identity.proof == proof


@pytest.mark.asyncio
async def test_whatsapp_supports_complete_address_free_delivery_and_action_surface() -> None:
    whatsapp = FakeWhatsApp()
    prepared = await whatsapp.prepare(
        _request(
            WhatsAppPrepareRequest,
            request_id="prepare-1",
            occurrence_id="occurrence-1",
            recipient=PERSON,
            subject=SUBJECT,
            template_ref=PO_APPROVAL_PENDING_RELEASE.message_template_ref,
            address_grant_ref="grant:opaque",
            action_digest="sha256:action",
            logical_time=NOW,
        )
    )
    assert prepared.intent is not None
    send_values = {
        "occurrence_id": "occurrence-1",
        "recipient": PERSON,
        "intent_digest": prepared.intent.intent_digest,
        "prepared_message_ref": prepared.intent.prepared_message_ref,
        "invocation_id": "send-invocation-1",
        "logical_time": NOW,
    }
    sent = await whatsapp.send_prepared(
        _request(WhatsAppSendRequest, request_id="send-1", **send_values)
    )
    replay = await whatsapp.send_prepared(
        _request(WhatsAppSendRequest, request_id="send-1", **send_values)
    )
    reconciled = await whatsapp.reconcile(
        _request(
            WhatsAppReconcileRequest,
            request_id="reconcile-1",
            invocation_id="send-invocation-1",
            logical_time=NOW,
        )
    )
    event = await whatsapp.normalize_event(
        _request(
            WhatsAppNormalizeEventRequest,
            request_id="event-1",
            provider_event_ref="provider-event-opaque",
            occurrence_id="occurrence-1",
            provider_message_ref="provider-message-opaque",
            kind="delivered",
            observed_at=NOW,
        )
    )
    action = await whatsapp.explicit_action(
        _request(
            WhatsAppExplicitActionRequest,
            request_id="action-1",
            provider_action_ref="provider-action-opaque",
            occurrence_id="occurrence-1",
            nonce="opaque-single-use-nonce",
            action_digest="sha256:action",
            expires_at=NOW + datetime.timedelta(minutes=5),
            observed_at=NOW,
        )
    )
    assert sent == replay
    assert sent.receipt == reconciled.receipt
    assert sent.receipt and sent.receipt.accepted_at == NOW
    assert event.event and event.event.kind == "delivered"
    assert action.action and action.provider_identity_ref == "identity:provider-action-opaque"

    conflict = await whatsapp.send_prepared(
        _request(
            WhatsAppSendRequest,
            request_id="send-2",
            **{**send_values, "intent_digest": "sha256:different"},
        )
    )
    assert conflict.failure and conflict.failure.code == "conflict"


@pytest.mark.asyncio
async def test_evidence_store_and_assembler_are_content_addressed_and_metadata_only() -> None:
    store = FakeEvidenceStore()
    contact = FakeContact()
    contact.add_audience(
        SUBJECT,
        (PERSON,),
        source_version=5,
        observed_at=NOW,
        selector_digest="sha256:approvers",
    )
    audience = await contact.resolve_audience(
        _request(
            ContactAudienceRequest,
            request_id="audience-assemble",
            subject=SUBJECT,
            selector_digest="sha256:approvers",
            logical_time=NOW,
            maximum_age_seconds=60,
        )
    )
    assembled = await EvidenceAssembler(store).assemble(
        _request(
            AssembleEvidenceRequest,
            request_id="assemble-1",
            projection=_projection(),
            audience=audience,
            logical_time=NOW,
            maximum_age_seconds=60,
        )
    )
    assert assembled.manifest and assembled.artifact
    assert assembled.artifact.evidence_digest == assembled.manifest.content_digest()
    stored = await store.get(
        _request(
            EvidenceStoreGetRequest,
            request_id="get-1",
            evidence_digest=assembled.artifact.evidence_digest,
        )
    )
    assert stored.payload == assembled.manifest.model_dump(mode="json")
    assert set(stored.payload) == {
        "subject",
        "source_version",
        "source_observed_at",
        "source_projection_digest",
        "audience_refs",
        "audience_source_version",
        "audience_observed_at",
        "audience_resolution_digest",
        "assembled_at",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field_name", ["phone", "email", "postal_address", "message_body", "jwt", "secret"]
)
async def test_evidence_store_rejects_sensitive_fields(field_name: str) -> None:
    store = FakeEvidenceStore()
    sensitive = await store.put(
        _request(
            EvidenceStorePutRequest,
            request_id=f"put-sensitive-{field_name}",
            payload={field_name: "must not enter Reminder evidence"},
        )
    )
    assert sensitive.failure and sensitive.failure.code == "invalid"


@pytest.mark.asyncio
async def test_assembler_returns_typed_stale_and_unavailable_deficiencies() -> None:
    store = FakeEvidenceStore()
    audience = FakeContact()
    audience.add_audience(
        SUBJECT,
        (PERSON,),
        source_version=1,
        observed_at=NOW,
        selector_digest="sha256:selector",
    )
    resolved = await audience.resolve_audience(
        _request(
            ContactAudienceRequest,
            request_id="resolve-stale",
            subject=SUBJECT,
            selector_digest="sha256:selector",
            logical_time=NOW,
            maximum_age_seconds=60,
        )
    )
    stale = await EvidenceAssembler(store).assemble(
        _request(
            AssembleEvidenceRequest,
            request_id="assemble-stale",
            projection=_projection(observed_at=NOW - datetime.timedelta(minutes=2)),
            audience=resolved,
            logical_time=NOW,
            maximum_age_seconds=60,
        )
    )
    store.available = False
    unavailable = await EvidenceAssembler(store).assemble(
        _request(
            AssembleEvidenceRequest,
            request_id="assemble-unavailable",
            projection=_projection(),
            audience=resolved,
            logical_time=NOW,
            maximum_age_seconds=60,
        )
    )
    assert stale.deficiencies[0].code == "stale"
    assert unavailable.deficiencies[0].code == "unavailable"


@pytest.mark.asyncio
async def test_event_backbone_is_idempotent_and_delivers_at_least_once_duplicates() -> None:
    backbone = FakeEventBackbone(delivery_copies=2)
    envelope = EventEnvelope(
        event_id="event-17",
        event_type="erp.po.pending",
        aggregate=SUBJECT,
        aggregate_version=8,
        occurred_at=NOW,
        published_at=NOW,
        payload_evidence_digest="sha256:payload",
    )
    request = _request(EventPublishRequest, request_id="publish-1", envelope=envelope)
    first = await backbone.publish(request)
    replay = await backbone.publish(request)
    deliveries = [delivery async for delivery in backbone.deliveries()]
    assert first == replay
    assert [delivery.delivery_attempt for delivery in deliveries] == [1, 2]
    assert all(delivery.envelope == envelope for delivery in deliveries)

    conflict = await backbone.publish(
        _request(
            EventPublishRequest,
            request_id="publish-2",
            envelope=envelope.model_copy(update={"aggregate_version": 9}),
        )
    )
    assert conflict.failure and conflict.failure.code == "conflict"


@pytest.mark.asyncio
async def test_gateway_harness_fences_token_capability_and_invocation_replays() -> None:
    gateway = FakeGatewayHarness()
    token_digest = gateway.register_token(
        GatewayTokenClaims(
            issuer="gateway",
            audience="app://reminder",
            installation_id="reminder-installation-a",
            capabilities=("reminder.evaluate/v1",),
            issued_at=NOW,
            expires_at=NOW + datetime.timedelta(minutes=5),
        )
    )
    values = {
        "invocation_id": "invocation-1",
        "token_digest": token_digest,
        "required_capability": "reminder.evaluate/v1",
        "installation_id": "reminder-installation-a",
        "logical_time": NOW,
    }
    first = await gateway.authorize(
        _request(GatewayInvocationRequest, request_id="gateway-1", **values)
    )
    replay = await gateway.authorize(
        _request(GatewayInvocationRequest, request_id="gateway-1", **values)
    )
    denied = await gateway.authorize(
        _request(
            GatewayInvocationRequest,
            request_id="gateway-denied",
            **{**values, "invocation_id": "invocation-2", "required_capability": "admin"},
        )
    )
    conflict = await gateway.authorize(
        _request(
            GatewayInvocationRequest,
            request_id="gateway-conflict",
            **{**values, "logical_time": NOW + datetime.timedelta(seconds=1)},
        )
    )
    expired = await gateway.authorize(
        _request(
            GatewayInvocationRequest,
            request_id="gateway-expired",
            **{
                **values,
                "invocation_id": "invocation-3",
                "logical_time": NOW + datetime.timedelta(minutes=5),
            },
        )
    )
    assert first.authorized and not first.replay
    assert replay.authorized and replay.replay
    assert denied.failure and denied.failure.reason == "capability_denied"
    assert conflict.failure and conflict.failure.code == "conflict"
    assert expired.failure and expired.failure.reason == "token_outside_validity_window"
