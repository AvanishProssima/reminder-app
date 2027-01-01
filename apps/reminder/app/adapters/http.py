"""HTTP implementations of the frozen neighboring-App contracts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TypeVar

import httpx
from pydantic import BaseModel

from apps.reminder.app.settings import Settings
from contracts.v1.dependencies import (
    ContactAudienceRequest,
    ContactAudienceResult,
    ContactChannelEligibilityRequest,
    ContactChannelEligibilityResult,
    ContactIdentityProofRequest,
    ContactIdentityProofResult,
    DependencyFailure,
    ERPAuthoritativeProjectionReadRequest,
    ERPAuthoritativeProjectionReadResult,
    ERPLiveRevalidationRequest,
    ERPLiveRevalidationResult,
    ERPProjectionReadRequest,
    ERPProjectionReadResult,
    EventPublishRequest,
    EventPublishResult,
    EvidenceStoreGetRequest,
    EvidenceStoreGetResult,
    EvidenceStorePutRequest,
    EvidenceStorePutResult,
    GatewayInvocationRequest,
    GatewayInvocationResult,
    WhatsAppExplicitActionRequest,
    WhatsAppExplicitActionResult,
    WhatsAppNormalizeEventRequest,
    WhatsAppNormalizeEventResult,
    WhatsAppPrepareRequest,
    WhatsAppPrepareResult,
    WhatsAppReconcileRequest,
    WhatsAppReconcileResult,
    WhatsAppSendRequest,
    WhatsAppSendResult,
)

ResultT = TypeVar("ResultT", bound=BaseModel)


class _HttpAdapter:
    def __init__(self, client: httpx.AsyncClient, dependency: str) -> None:
        self.client = client
        self.dependency = dependency

    async def _post(
        self, path: str, request: BaseModel, result_type: type[ResultT]
    ) -> ResultT:
        try:
            response = await self.client.post(path, json=request.model_dump(mode="json"))
            response.raise_for_status()
            return result_type.model_validate(response.json())
        except (httpx.HTTPError, ValueError) as exc:
            retryable = isinstance(exc, (httpx.TimeoutException, httpx.NetworkError))
            failure = DependencyFailure.model_validate(
                {
                    "dependency": self.dependency,
                    "code": "unavailable" if retryable else "invalid",
                    "reason": "transport_unavailable" if retryable else "invalid_response",
                    "retryable": retryable,
                }
            )
            payload: dict[str, object] = {"failure": failure.model_dump(mode="json")}
            if result_type is GatewayInvocationResult:
                payload["authorized"] = False
            elif result_type is EventPublishResult:
                payload["accepted"] = False
            return result_type.model_validate(payload)


class HttpERPAdapter(_HttpAdapter):
    def __init__(self, client: httpx.AsyncClient) -> None:
        super().__init__(client, "erp")

    async def read_projection(self, request: ERPProjectionReadRequest) -> ERPProjectionReadResult:
        return await self._post("/v1/projections/read", request, ERPProjectionReadResult)

    async def read_authoritative_projection(
        self, request: ERPAuthoritativeProjectionReadRequest
    ) -> ERPAuthoritativeProjectionReadResult:
        return await self._post(
            "/v1/projections/authoritative", request, ERPAuthoritativeProjectionReadResult
        )

    async def revalidate(
        self, request: ERPLiveRevalidationRequest
    ) -> ERPLiveRevalidationResult:
        return await self._post("/v1/projections/revalidate", request, ERPLiveRevalidationResult)


class HttpContactAdapter(_HttpAdapter):
    def __init__(self, client: httpx.AsyncClient) -> None:
        super().__init__(client, "contact")

    async def resolve_audience(self, request: ContactAudienceRequest) -> ContactAudienceResult:
        return await self._post("/v1/audiences/resolve", request, ContactAudienceResult)

    async def check_channel(
        self, request: ContactChannelEligibilityRequest
    ) -> ContactChannelEligibilityResult:
        return await self._post(
            "/v1/channels/eligibility", request, ContactChannelEligibilityResult
        )

    async def prove_identity(
        self, request: ContactIdentityProofRequest
    ) -> ContactIdentityProofResult:
        return await self._post(
            "/v1/acknowledgements/identity-proof", request, ContactIdentityProofResult
        )


class HttpWhatsAppAdapter(_HttpAdapter):
    def __init__(self, client: httpx.AsyncClient) -> None:
        super().__init__(client, "whatsapp")

    async def prepare(self, request: WhatsAppPrepareRequest) -> WhatsAppPrepareResult:
        return await self._post("/v1/messages/prepare", request, WhatsAppPrepareResult)

    async def send_prepared(self, request: WhatsAppSendRequest) -> WhatsAppSendResult:
        return await self._post("/v1/messages/send-prepared", request, WhatsAppSendResult)

    async def reconcile(self, request: WhatsAppReconcileRequest) -> WhatsAppReconcileResult:
        return await self._post("/v1/messages/reconcile", request, WhatsAppReconcileResult)

    async def normalize_event(
        self, request: WhatsAppNormalizeEventRequest
    ) -> WhatsAppNormalizeEventResult:
        return await self._post("/v1/events/normalize", request, WhatsAppNormalizeEventResult)

    async def explicit_action(
        self, request: WhatsAppExplicitActionRequest
    ) -> WhatsAppExplicitActionResult:
        return await self._post("/v1/actions/explicit", request, WhatsAppExplicitActionResult)


class HttpEvidenceStoreAdapter(_HttpAdapter):
    def __init__(self, client: httpx.AsyncClient) -> None:
        super().__init__(client, "evidence_store")

    async def put(self, request: EvidenceStorePutRequest) -> EvidenceStorePutResult:
        return await self._post("/v1/evidence", request, EvidenceStorePutResult)

    async def get(self, request: EvidenceStoreGetRequest) -> EvidenceStoreGetResult:
        return await self._post("/v1/evidence/read", request, EvidenceStoreGetResult)


class HttpEventBackboneAdapter(_HttpAdapter):
    def __init__(self, client: httpx.AsyncClient) -> None:
        super().__init__(client, "event_backbone")

    async def publish(self, request: EventPublishRequest) -> EventPublishResult:
        return await self._post("/v1/events/publish", request, EventPublishResult)


class HttpGatewayAdapter(_HttpAdapter):
    def __init__(self, client: httpx.AsyncClient) -> None:
        super().__init__(client, "gateway")

    async def authorize(self, request: GatewayInvocationRequest) -> GatewayInvocationResult:
        return await self._post("/v1/invocations/authorize", request, GatewayInvocationResult)


@dataclass
class HttpAdapterBundle:
    erp: HttpERPAdapter
    contact: HttpContactAdapter
    whatsapp: HttpWhatsAppAdapter
    evidence_store: HttpEvidenceStoreAdapter
    event_backbone: HttpEventBackboneAdapter
    gateway: HttpGatewayAdapter
    clients: tuple[httpx.AsyncClient, ...]

    async def aclose(self) -> None:
        for client in self.clients:
            await client.aclose()


def build_http_adapters(settings: Settings) -> HttpAdapterBundle:
    """Build production clients only after endpoint configuration is complete."""
    urls = (
        settings.erp_base_url,
        settings.contact_base_url,
        settings.whatsapp_base_url,
        settings.evidence_store_base_url,
        settings.event_backbone_base_url,
        settings.gateway_base_url,
    )
    if any(url is None for url in urls):
        raise ValueError("every neighboring-App endpoint is required")
    clients = tuple(
        httpx.AsyncClient(base_url=url, timeout=httpx.Timeout(10.0))
        for url in urls
        if url is not None
    )
    return HttpAdapterBundle(
        erp=HttpERPAdapter(clients[0]),
        contact=HttpContactAdapter(clients[1]),
        whatsapp=HttpWhatsAppAdapter(clients[2]),
        evidence_store=HttpEvidenceStoreAdapter(clients[3]),
        event_backbone=HttpEventBackboneAdapter(clients[4]),
        gateway=HttpGatewayAdapter(clients[5]),
        clients=clients,
    )
