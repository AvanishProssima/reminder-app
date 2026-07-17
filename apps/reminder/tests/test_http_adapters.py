from __future__ import annotations

import datetime

import httpx

from apps.reminder.app.adapters import (
    HttpContactAdapter,
    HttpERPAdapter,
    HttpEventBackboneAdapter,
    HttpEvidenceStoreAdapter,
    HttpGatewayAdapter,
    HttpWhatsAppAdapter,
)
from apps.reminder.app.settings import Settings
from contracts.v1.dependencies import (
    ContactAudienceRequest,
    ERPProjectionReadRequest,
    EventEnvelope,
    EventPublishRequest,
    EvidenceStoreGetRequest,
    GatewayInvocationRequest,
    WhatsAppReconcileRequest,
)
from contracts.v1.identifiers import ResourceReference

NOW = datetime.datetime(2026, 7, 18, 12, 0, tzinfo=datetime.UTC)
SUBJECT = ResourceReference(
    installation_id="erp", resource_type="erp.tender/v1", resource_id="tender-1"
)


def _signed(request):
    return request.model_copy(update={"request_fingerprint": request.expected_fingerprint()})


async def test_real_http_adapters_use_frozen_request_and_result_contracts() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path == "/v1/events/publish":
            return httpx.Response(200, json={"accepted": True})
        if request.url.path == "/v1/invocations/authorize":
            return httpx.Response(200, json={"authorized": True})
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(
        base_url="https://neighbor.test", transport=httpx.MockTransport(handler)
    ) as client:
        erp = await HttpERPAdapter(client).read_projection(
            _signed(
                ERPProjectionReadRequest(
                    request_id="erp-1",
                    request_fingerprint="",
                    subject=SUBJECT,
                    required_fields=("dueDate",),
                    logical_time=NOW,
                    maximum_age_seconds=60,
                )
            )
        )
        contact = await HttpContactAdapter(client).resolve_audience(
            _signed(
                ContactAudienceRequest(
                    request_id="contact-1",
                    request_fingerprint="",
                    subject=SUBJECT,
                    selector_digest="sha256:selector",
                    logical_time=NOW,
                    maximum_age_seconds=60,
                )
            )
        )
        whatsapp = await HttpWhatsAppAdapter(client).reconcile(
            _signed(
                WhatsAppReconcileRequest(
                    request_id="whatsapp-1",
                    request_fingerprint="",
                    invocation_id="send-1",
                    logical_time=NOW,
                )
            )
        )
        evidence = await HttpEvidenceStoreAdapter(client).get(
            _signed(
                EvidenceStoreGetRequest(
                    request_id="evidence-1",
                    request_fingerprint="",
                    evidence_digest="sha256:evidence",
                )
            )
        )
        event = await HttpEventBackboneAdapter(client).publish(
            _signed(
                EventPublishRequest(
                    request_id="event-1",
                    request_fingerprint="",
                    envelope=EventEnvelope(
                        event_id="event-1",
                        event_type="test/v1",
                        aggregate=SUBJECT,
                        aggregate_version=1,
                        occurred_at=NOW,
                        published_at=NOW,
                        payload_evidence_digest="sha256:event",
                    ),
                )
            )
        )
        gateway = await HttpGatewayAdapter(client).authorize(
            _signed(
                GatewayInvocationRequest(
                    request_id="gateway-1",
                    request_fingerprint="",
                    invocation_id="invocation-1",
                    token_digest="sha256:token",
                    required_capability="reminder.evaluate/v1",
                    installation_id="install-1",
                    logical_time=NOW,
                )
            )
        )

    assert all(result.failure is None for result in (erp, contact, whatsapp, evidence))
    assert event.accepted and gateway.authorized
    assert len(seen) == 6


async def test_http_transport_failure_is_typed_and_retryable() -> None:
    def unavailable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    async with httpx.AsyncClient(
        base_url="https://neighbor.test", transport=httpx.MockTransport(unavailable)
    ) as client:
        result = await HttpEvidenceStoreAdapter(client).get(
            _signed(
                EvidenceStoreGetRequest(
                    request_id="evidence-2",
                    request_fingerprint="",
                    evidence_digest="sha256:evidence",
                )
            )
        )
    assert result.failure is not None
    assert result.failure.code == "unavailable" and result.failure.retryable


def test_production_configuration_fails_closed_without_real_integrations() -> None:
    incomplete = Settings(environment="production", token_verify_signature=True)
    try:
        incomplete.validate_production()
    except ValueError as exc:
        assert "endpoint" in str(exc)
    else:
        raise AssertionError("incomplete production configuration was accepted")

    complete = Settings(
        environment="production",
        token_verify_signature=True,
        erp_base_url="https://erp.test",
        contact_base_url="https://contact.test",
        whatsapp_base_url="https://whatsapp.test",
        evidence_store_base_url="https://evidence.test",
        event_backbone_base_url="https://events.test",
        gateway_base_url="https://gateway.test",
    )
    complete.validate_production()
