from __future__ import annotations

import datetime
import json
from collections import deque
from collections.abc import AsyncIterator
from copy import deepcopy
from pathlib import Path
from typing import Protocol, cast

from pydantic import JsonValue

from contracts.v1.acknowledgement import (
    AcknowledgementIdentityProof,
    ExplicitAcknowledgementAction,
)
from contracts.v1.canonical import canonical_bytes, digest
from contracts.v1.channel import ChannelMessageEvent, EffectReceipt, RenderedMessageIntent
from contracts.v1.dependencies import (
    AssembledEvidenceManifest,
    AssembleEvidenceRequest,
    AssembleEvidenceResult,
    ContactAudienceRequest,
    ContactAudienceResult,
    ContactChannelEligibilityRequest,
    ContactChannelEligibilityResult,
    ContactIdentityProofRequest,
    ContactIdentityProofResult,
    DependencyFailure,
    ERPAuthoritativeProjection,
    ERPAuthoritativeProjectionReadRequest,
    ERPAuthoritativeProjectionReadResult,
    ERPLiveRevalidationRequest,
    ERPLiveRevalidationResult,
    ERPProjectionEvidence,
    ERPProjectionReadRequest,
    ERPProjectionReadResult,
    EventDelivery,
    EventEnvelope,
    EventPublishRequest,
    EventPublishResult,
    EvidenceArtifactReference,
    EvidenceStoreGetRequest,
    EvidenceStoreGetResult,
    EvidenceStorePutRequest,
    EvidenceStorePutResult,
    FingerprintedRequest,
    GatewayInvocationRequest,
    GatewayInvocationResult,
    GatewayTokenClaims,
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
from contracts.v1.identifiers import PersonReference, ResourceReference

ResourceKey = tuple[str, str, str]


def resource_key(reference: ResourceReference) -> ResourceKey:
    return (reference.installation_id, reference.resource_type, reference.resource_id)


def request_fingerprint(values: dict[str, object]) -> str:
    return digest(values)


def _failure(
    dependency: str,
    code: str,
    reason: str,
    *,
    retryable: bool = False,
) -> DependencyFailure:
    return DependencyFailure.model_validate(
        {
            "dependency": dependency,
            "code": code,
            "reason": reason,
            "retryable": retryable,
        }
    )


class _RequestFence:
    def __init__(self) -> None:
        self._requests: dict[str, str] = {}

    def check(self, request: FingerprintedRequest, dependency: str) -> DependencyFailure | None:
        if not request.fingerprint_is_valid():
            return _failure(dependency, "invalid", "request_fingerprint_mismatch")
        previous = self._requests.get(request.request_id)
        if previous is not None and previous != request.request_fingerprint:
            return _failure(dependency, "conflict", "request_id_fingerprint_conflict")
        self._requests[request.request_id] = request.request_fingerprint
        return None


class ERPProjectionReader(Protocol):
    async def read_projection(
        self, request: ERPProjectionReadRequest
    ) -> ERPProjectionReadResult: ...


class ERPAuthoritativeProjectionReader(Protocol):
    async def read_authoritative_projection(
        self, request: ERPAuthoritativeProjectionReadRequest
    ) -> ERPAuthoritativeProjectionReadResult: ...


class ERPLiveRevalidator(Protocol):
    async def revalidate(
        self, request: ERPLiveRevalidationRequest
    ) -> ERPLiveRevalidationResult: ...


class ContactAudienceResolver(Protocol):
    async def resolve_audience(self, request: ContactAudienceRequest) -> ContactAudienceResult: ...


class ContactChannelEligibility(Protocol):
    async def check_channel(
        self, request: ContactChannelEligibilityRequest
    ) -> ContactChannelEligibilityResult: ...


class ContactAcknowledgementIdentity(Protocol):
    async def prove_identity(
        self, request: ContactIdentityProofRequest
    ) -> ContactIdentityProofResult: ...


class WhatsAppClient(Protocol):
    async def prepare(self, request: WhatsAppPrepareRequest) -> WhatsAppPrepareResult: ...

    async def send_prepared(self, request: WhatsAppSendRequest) -> WhatsAppSendResult: ...

    async def reconcile(self, request: WhatsAppReconcileRequest) -> WhatsAppReconcileResult: ...

    async def normalize_event(
        self, request: WhatsAppNormalizeEventRequest
    ) -> WhatsAppNormalizeEventResult: ...

    async def explicit_action(
        self, request: WhatsAppExplicitActionRequest
    ) -> WhatsAppExplicitActionResult: ...


class EvidenceStore(Protocol):
    async def put(self, request: EvidenceStorePutRequest) -> EvidenceStorePutResult: ...

    async def get(self, request: EvidenceStoreGetRequest) -> EvidenceStoreGetResult: ...


class EventPublisher(Protocol):
    async def publish(self, request: EventPublishRequest) -> EventPublishResult: ...


class EventConsumer(Protocol):
    def deliveries(self) -> AsyncIterator[EventDelivery]: ...


class FakeERP(ERPProjectionReader, ERPAuthoritativeProjectionReader, ERPLiveRevalidator):
    def __init__(self) -> None:
        self._fence = _RequestFence()
        self._projections: dict[ResourceKey, ERPProjectionEvidence] = {}
        self._projection_fields: dict[ResourceKey, dict[str, JsonValue]] = {}
        self._eligible: dict[ResourceKey, bool] = {}
        self._failures: dict[tuple[str, ResourceKey], DependencyFailure] = {}

    def add_projection(self, evidence: ERPProjectionEvidence, *, eligible: bool = True) -> None:
        key = resource_key(evidence.subject)
        self._projections[key] = evidence
        self._eligible[key] = eligible

    def add_authoritative_projection(
        self,
        evidence: ERPProjectionEvidence,
        fields: dict[str, JsonValue],
        *,
        eligible: bool = True,
    ) -> None:
        self.add_projection(evidence, eligible=eligible)
        self._projection_fields[resource_key(evidence.subject)] = deepcopy(fields)

    def fail(self, operation: str, subject: ResourceReference, failure: DependencyFailure) -> None:
        self._failures[(operation, resource_key(subject))] = failure

    async def read_projection(self, request: ERPProjectionReadRequest) -> ERPProjectionReadResult:
        failure = self._fence.check(request, "erp")
        key = resource_key(request.subject)
        failure = failure or self._failures.get(("projection", key))
        evidence = self._projections.get(key)
        if failure:
            return ERPProjectionReadResult(failure=failure)
        if evidence is None:
            return ERPProjectionReadResult(failure=_failure("erp", "missing", "subject_missing"))
        age = request.logical_time - evidence.observed_at
        if age > datetime.timedelta(seconds=request.maximum_age_seconds):
            return ERPProjectionReadResult(failure=_failure("erp", "stale", "projection_stale"))
        return ERPProjectionReadResult(evidence=evidence)

    async def read_authoritative_projection(
        self, request: ERPAuthoritativeProjectionReadRequest
    ) -> ERPAuthoritativeProjectionReadResult:
        failure = self._fence.check(request, "erp")
        key = resource_key(request.subject)
        failure = failure or self._failures.get(("projection", key))
        evidence = self._projections.get(key)
        fields = self._projection_fields.get(key)
        if failure:
            return ERPAuthoritativeProjectionReadResult(failure=failure)
        if evidence is None or fields is None:
            return ERPAuthoritativeProjectionReadResult(
                failure=_failure("erp", "missing", "subject_missing")
            )
        if (
            request.minimum_source_version is not None
            and evidence.source_version < request.minimum_source_version
        ):
            return ERPAuthoritativeProjectionReadResult(
                failure=_failure("erp", "stale", "source_version_behind", retryable=True)
            )
        age = request.logical_time - evidence.observed_at
        if age > datetime.timedelta(seconds=request.maximum_age_seconds):
            return ERPAuthoritativeProjectionReadResult(
                failure=_failure("erp", "stale", "projection_stale")
            )
        missing = [field for field in request.required_fields if field not in fields]
        if missing:
            return ERPAuthoritativeProjectionReadResult(
                failure=_failure("erp", "missing", "required_fields_missing")
            )
        return ERPAuthoritativeProjectionReadResult(
            projection=ERPAuthoritativeProjection(
                evidence=evidence,
                fields={field: deepcopy(fields[field]) for field in request.required_fields},
            )
        )

    async def revalidate(self, request: ERPLiveRevalidationRequest) -> ERPLiveRevalidationResult:
        failure = self._fence.check(request, "erp")
        key = resource_key(request.subject)
        failure = failure or self._failures.get(("revalidation", key))
        evidence = self._projections.get(key)
        if failure:
            return ERPLiveRevalidationResult(failure=failure)
        if evidence is None:
            return ERPLiveRevalidationResult(
                failure=_failure("erp", "missing", "subject_missing")
            )
        if evidence.source_version < request.expected_source_version:
            return ERPLiveRevalidationResult(
                failure=_failure("erp", "stale", "source_version_behind")
            )
        eligible = self._eligible[key]
        result_digest = digest(
            {
                "eligible": eligible,
                "projection_digest": evidence.projection_digest,
                "schedule_digest": request.schedule_digest,
                "source_version": evidence.source_version,
            }
        )
        return ERPLiveRevalidationResult(
            eligible=eligible,
            source_version=evidence.source_version,
            observed_at=request.logical_time,
            revalidation_digest=result_digest,
        )


class FakeContact(
    ContactAudienceResolver,
    ContactChannelEligibility,
    ContactAcknowledgementIdentity,
):
    def __init__(self) -> None:
        self._fence = _RequestFence()
        self._audiences: dict[tuple[ResourceKey, str], ContactAudienceResult] = {}
        self._eligibility: dict[ResourceKey, bool] = {}
        self._identities: dict[str, AcknowledgementIdentityProof] = {}
        self._unavailable: set[str] = set()

    def add_audience(
        self,
        subject: ResourceReference,
        people: tuple[PersonReference, ...],
        *,
        source_version: int,
        observed_at: datetime.datetime,
        selector_digest: str,
    ) -> None:
        resolution_digest = digest(
            {
                "people": [person.model_dump(mode="json") for person in people],
                "selector_digest": selector_digest,
                "source_version": source_version,
            }
        )
        self._audiences[(resource_key(subject), selector_digest)] = ContactAudienceResult(
            people=people,
            source_version=source_version,
            observed_at=observed_at,
            resolution_digest=resolution_digest,
        )

    def set_eligible(self, person: PersonReference, eligible: bool) -> None:
        self._eligibility[resource_key(person)] = eligible

    def add_identity(self, provider_identity_ref: str, proof: AcknowledgementIdentityProof) -> None:
        self._identities[provider_identity_ref] = proof

    def set_unavailable(self, operation: str) -> None:
        self._unavailable.add(operation)

    async def resolve_audience(self, request: ContactAudienceRequest) -> ContactAudienceResult:
        failure = self._fence.check(request, "contact")
        result = self._audiences.get((resource_key(request.subject), request.selector_digest))
        if failure:
            return ContactAudienceResult(failure=failure)
        if "audience" in self._unavailable:
            return ContactAudienceResult(
                failure=_failure("contact", "unavailable", "audience_unavailable", retryable=True)
            )
        if result is None:
            return ContactAudienceResult(failure=_failure("contact", "missing", "audience_missing"))
        if result.observed_at is None or (
            request.logical_time - result.observed_at
            > datetime.timedelta(seconds=request.maximum_age_seconds)
        ):
            return ContactAudienceResult(failure=_failure("contact", "stale", "audience_stale"))
        if not result.people:
            return ContactAudienceResult(failure=_failure("contact", "invalid", "audience_empty"))
        return result

    async def check_channel(
        self, request: ContactChannelEligibilityRequest
    ) -> ContactChannelEligibilityResult:
        failure = self._fence.check(request, "contact")
        if failure:
            return ContactChannelEligibilityResult(failure=failure)
        if "eligibility" in self._unavailable:
            return ContactChannelEligibilityResult(
                failure=_failure(
                    "contact", "unavailable", "eligibility_unavailable", retryable=True
                )
            )
        key = resource_key(request.person)
        if key not in self._eligibility:
            return ContactChannelEligibilityResult(
                failure=_failure("contact", "missing", "person_missing")
            )
        eligible = self._eligibility[key]
        eligibility_digest = digest(
            {"eligible": eligible, "occurrence_id": request.occurrence_id, "person": key}
        )
        return ContactChannelEligibilityResult(
            eligible=eligible,
            address_grant_ref=f"grant:{eligibility_digest}" if eligible else None,
            eligibility_digest=eligibility_digest,
        )

    async def prove_identity(
        self, request: ContactIdentityProofRequest
    ) -> ContactIdentityProofResult:
        failure = self._fence.check(request, "contact")
        if failure:
            return ContactIdentityProofResult(failure=failure)
        if "identity" in self._unavailable:
            return ContactIdentityProofResult(
                failure=_failure("contact", "unavailable", "identity_unavailable", retryable=True)
            )
        proof = self._identities.get(request.provider_identity_ref)
        if proof is None:
            return ContactIdentityProofResult(
                failure=_failure("contact", "missing", "identity_unknown")
            )
        return ContactIdentityProofResult(proof=proof)


class FakeWhatsApp(WhatsAppClient):
    def __init__(self) -> None:
        self._fence = _RequestFence()
        self._receipts: dict[str, tuple[str, EffectReceipt]] = {}
        self._unavailable: set[str] = set()

    def set_unavailable(self, operation: str) -> None:
        self._unavailable.add(operation)

    def _check(self, request: FingerprintedRequest, operation: str) -> DependencyFailure | None:
        failure = self._fence.check(request, "whatsapp")
        if failure:
            return failure
        if operation in self._unavailable:
            return _failure("whatsapp", "unavailable", f"{operation}_unavailable", retryable=True)
        return None

    async def prepare(self, request: WhatsAppPrepareRequest) -> WhatsAppPrepareResult:
        failure = self._check(request, "prepare")
        if failure:
            return WhatsAppPrepareResult(failure=failure)
        intent_digest = digest(
            {
                "action_digest": request.action_digest,
                "address_grant_ref": request.address_grant_ref,
                "occurrence_id": request.occurrence_id,
                "recipient": request.recipient.model_dump(mode="json"),
                "subject": request.subject.model_dump(mode="json"),
                "template": request.template_ref.model_dump(mode="json"),
            }
        )
        return WhatsAppPrepareResult(
            intent=RenderedMessageIntent(
                intent_digest=intent_digest,
                prepared_message_ref=f"prepared:{intent_digest}",
                envelope_check_digest=digest({"intent_digest": intent_digest, "version": 1}),
            )
        )

    async def send_prepared(self, request: WhatsAppSendRequest) -> WhatsAppSendResult:
        failure = self._check(request, "send")
        if failure:
            return WhatsAppSendResult(failure=failure)
        previous = self._receipts.get(request.invocation_id)
        if previous is not None:
            previous_fingerprint, receipt = previous
            if previous_fingerprint != request.request_fingerprint:
                return WhatsAppSendResult(
                    failure=_failure("whatsapp", "conflict", "invocation_fingerprint_conflict")
                )
            return WhatsAppSendResult(receipt=receipt)
        receipt = EffectReceipt(
            provider_invocation_id=request.invocation_id,
            outcome="provider_accepted",
            accepted_at=request.logical_time,
        )
        self._receipts[request.invocation_id] = (request.request_fingerprint, receipt)
        return WhatsAppSendResult(receipt=receipt)

    async def reconcile(self, request: WhatsAppReconcileRequest) -> WhatsAppReconcileResult:
        failure = self._check(request, "reconcile")
        if failure:
            return WhatsAppReconcileResult(failure=failure)
        stored = self._receipts.get(request.invocation_id)
        if stored is None:
            return WhatsAppReconcileResult(
                failure=_failure("whatsapp", "missing", "invocation_unknown")
            )
        return WhatsAppReconcileResult(receipt=stored[1])

    async def normalize_event(
        self, request: WhatsAppNormalizeEventRequest
    ) -> WhatsAppNormalizeEventResult:
        failure = self._check(request, "event")
        if failure:
            return WhatsAppNormalizeEventResult(failure=failure)
        return WhatsAppNormalizeEventResult(
            event=ChannelMessageEvent(
                occurrence_id=request.occurrence_id,
                kind=request.kind,
                observed_at=request.observed_at,
                provider_message_ref=request.provider_message_ref,
            )
        )

    async def explicit_action(
        self, request: WhatsAppExplicitActionRequest
    ) -> WhatsAppExplicitActionResult:
        failure = self._check(request, "action")
        if failure:
            return WhatsAppExplicitActionResult(failure=failure)
        if request.observed_at > request.expires_at:
            return WhatsAppExplicitActionResult(
                failure=_failure("whatsapp", "invalid", "action_expired")
            )
        return WhatsAppExplicitActionResult(
            action=ExplicitAcknowledgementAction(
                occurrence_id=request.occurrence_id,
                nonce=request.nonce,
                action_digest=request.action_digest,
                expires_at=request.expires_at,
            ),
            provider_identity_ref=f"identity:{request.provider_action_ref}",
        )


_FORBIDDEN_EVIDENCE_KEYS = {"address", "body", "email", "jwt", "message", "phone", "secret"}


def _contains_forbidden_key(value: object) -> bool:
    if isinstance(value, dict):
        for key, nested in value.items():
            lowered = str(key).lower()
            if any(part in lowered for part in _FORBIDDEN_EVIDENCE_KEYS):
                return True
            if _contains_forbidden_key(nested):
                return True
    elif isinstance(value, list | tuple):
        return any(_contains_forbidden_key(item) for item in value)
    return False


class FakeEvidenceStore(EvidenceStore):
    def __init__(self) -> None:
        self._fence = _RequestFence()
        self._payloads: dict[str, dict[str, JsonValue]] = {}
        self.available = True

    def remove_artifact(self, evidence_digest: str) -> None:
        self._payloads.pop(evidence_digest, None)

    def corrupt_artifact(self, evidence_digest: str) -> None:
        if evidence_digest in self._payloads:
            self._payloads[evidence_digest] = {"corrupt": True}

    async def put(self, request: EvidenceStorePutRequest) -> EvidenceStorePutResult:
        failure = self._fence.check(request, "evidence_store")
        if failure:
            return EvidenceStorePutResult(failure=failure)
        if not self.available:
            return EvidenceStorePutResult(
                failure=_failure(
                    "evidence_store", "unavailable", "store_unavailable", retryable=True
                )
            )
        if _contains_forbidden_key(request.payload):
            return EvidenceStorePutResult(
                failure=_failure("evidence_store", "invalid", "sensitive_field_forbidden")
            )
        evidence_digest = digest(request.payload)
        payload_bytes = canonical_bytes(request.payload)
        self._payloads.setdefault(evidence_digest, deepcopy(request.payload))
        return EvidenceStorePutResult(
            artifact=EvidenceArtifactReference(
                evidence_digest=evidence_digest,
                size_bytes=len(payload_bytes),
            )
        )

    async def get(self, request: EvidenceStoreGetRequest) -> EvidenceStoreGetResult:
        failure = self._fence.check(request, "evidence_store")
        if failure:
            return EvidenceStoreGetResult(failure=failure)
        if not self.available:
            return EvidenceStoreGetResult(
                failure=_failure(
                    "evidence_store", "unavailable", "store_unavailable", retryable=True
                )
            )
        payload = self._payloads.get(request.evidence_digest)
        if payload is None:
            return EvidenceStoreGetResult(
                failure=_failure("evidence_store", "missing", "artifact_missing")
            )
        payload_bytes = canonical_bytes(payload)
        return EvidenceStoreGetResult(
            payload=deepcopy(payload),
            artifact=EvidenceArtifactReference(
                evidence_digest=request.evidence_digest,
                size_bytes=len(payload_bytes),
            ),
        )


class FileEvidenceStore(EvidenceStore):
    """Restart-safe deterministic Evidence Store fake backed by canonical JSON files."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self._fence = _RequestFence()

    def _path(self, evidence_digest: str) -> Path:
        prefix, separator, value = evidence_digest.partition(":")
        if prefix != "sha256" or separator != ":" or len(value) != 64:
            raise ValueError("invalid evidence digest")
        try:
            int(value, 16)
        except ValueError as exc:
            raise ValueError("invalid evidence digest") from exc
        return self.root / f"{value}.json"

    async def put(self, request: EvidenceStorePutRequest) -> EvidenceStorePutResult:
        failure = self._fence.check(request, "evidence_store")
        if failure:
            return EvidenceStorePutResult(failure=failure)
        if _contains_forbidden_key(request.payload):
            return EvidenceStorePutResult(
                failure=_failure("evidence_store", "invalid", "sensitive_field_forbidden")
            )
        payload_bytes = canonical_bytes(request.payload)
        evidence_digest = digest(request.payload)
        path = self._path(evidence_digest)
        if path.exists() and path.read_bytes() != payload_bytes:
            return EvidenceStorePutResult(
                failure=_failure("evidence_store", "conflict", "artifact_content_conflict")
            )
        if not path.exists():
            temporary = path.with_suffix(".tmp")
            temporary.write_bytes(payload_bytes)
            temporary.replace(path)
        return EvidenceStorePutResult(
            artifact=EvidenceArtifactReference(
                evidence_digest=evidence_digest,
                size_bytes=len(payload_bytes),
            )
        )

    async def get(self, request: EvidenceStoreGetRequest) -> EvidenceStoreGetResult:
        failure = self._fence.check(request, "evidence_store")
        if failure:
            return EvidenceStoreGetResult(failure=failure)
        try:
            path = self._path(request.evidence_digest)
        except ValueError:
            return EvidenceStoreGetResult(
                failure=_failure("evidence_store", "invalid", "evidence_digest_invalid")
            )
        if not path.exists():
            return EvidenceStoreGetResult(
                failure=_failure("evidence_store", "missing", "artifact_missing")
            )
        payload_bytes = path.read_bytes()
        try:
            payload = json.loads(payload_bytes)
        except (UnicodeDecodeError, json.JSONDecodeError):
            return EvidenceStoreGetResult(
                failure=_failure("evidence_store", "invalid", "artifact_invalid")
            )
        if not isinstance(payload, dict) or digest(payload) != request.evidence_digest:
            return EvidenceStoreGetResult(
                failure=_failure("evidence_store", "invalid", "artifact_digest_mismatch")
            )
        typed_payload = cast(dict[str, JsonValue], payload)
        return EvidenceStoreGetResult(
            payload=typed_payload,
            artifact=EvidenceArtifactReference(
                evidence_digest=request.evidence_digest,
                size_bytes=len(payload_bytes),
            ),
        )


class FakeEventBackbone(EventPublisher, EventConsumer):
    def __init__(self, *, delivery_copies: int = 1) -> None:
        if delivery_copies < 1:
            raise ValueError("delivery_copies must be at least one")
        self._fence = _RequestFence()
        self._events: dict[str, tuple[str, EventEnvelope]] = {}
        self._queue: deque[EventDelivery] = deque()
        self.delivery_copies = delivery_copies
        self.available = True

    async def publish(self, request: EventPublishRequest) -> EventPublishResult:
        failure = self._fence.check(request, "event_backbone")
        if failure:
            return EventPublishResult(accepted=False, failure=failure)
        if not self.available:
            return EventPublishResult(
                accepted=False,
                failure=_failure(
                    "event_backbone", "unavailable", "publisher_unavailable", retryable=True
                ),
            )
        envelope_digest = request.envelope.content_digest()
        existing = self._events.get(request.envelope.event_id)
        if existing is not None and existing[0] != envelope_digest:
            return EventPublishResult(
                accepted=False,
                failure=_failure("event_backbone", "conflict", "event_id_content_conflict"),
            )
        if existing is None:
            self._events[request.envelope.event_id] = (envelope_digest, request.envelope)
            for attempt in range(1, self.delivery_copies + 1):
                self._queue.append(
                    EventDelivery(
                        delivery_id=f"{request.envelope.event_id}:{attempt}",
                        envelope=request.envelope,
                        delivery_attempt=attempt,
                    )
                )
        return EventPublishResult(accepted=True, envelope_digest=envelope_digest)

    async def deliveries(self) -> AsyncIterator[EventDelivery]:
        while self._queue:
            yield self._queue.popleft()


class FakeGatewayHarness:
    """Deterministic authorization harness; only token digests cross the Reminder fence."""

    def __init__(self, *, audience: str = "app://reminder") -> None:
        self.audience = audience
        self._fence = _RequestFence()
        self._tokens: dict[str, GatewayTokenClaims] = {}
        self._invocations: dict[str, str] = {}

    def register_token(self, claims: GatewayTokenClaims) -> str:
        token_digest = digest(claims.model_dump(mode="json"))
        self._tokens[token_digest] = claims
        return token_digest

    async def authorize(self, request: GatewayInvocationRequest) -> GatewayInvocationResult:
        failure = self._fence.check(request, "gateway")
        if failure:
            return GatewayInvocationResult(authorized=False, failure=failure)
        claims = self._tokens.get(request.token_digest)
        if claims is None:
            return GatewayInvocationResult(
                authorized=False,
                failure=_failure("gateway", "invalid", "token_digest_unknown"),
            )
        if claims.audience != self.audience:
            return GatewayInvocationResult(
                authorized=False,
                failure=_failure("gateway", "invalid", "token_audience_mismatch"),
            )
        if request.logical_time < claims.issued_at or request.logical_time >= claims.expires_at:
            return GatewayInvocationResult(
                authorized=False,
                failure=_failure("gateway", "invalid", "token_outside_validity_window"),
            )
        if claims.installation_id != request.installation_id:
            return GatewayInvocationResult(
                authorized=False,
                failure=_failure("gateway", "invalid", "installation_mismatch"),
            )
        if request.required_capability not in claims.capabilities:
            return GatewayInvocationResult(
                authorized=False,
                failure=_failure("gateway", "invalid", "capability_denied"),
            )
        previous = self._invocations.get(request.invocation_id)
        if previous is not None and previous != request.request_fingerprint:
            return GatewayInvocationResult(
                authorized=False,
                failure=_failure("gateway", "conflict", "invocation_fingerprint_conflict"),
            )
        replay = previous is not None
        self._invocations[request.invocation_id] = request.request_fingerprint
        return GatewayInvocationResult(authorized=True, replay=replay)


class EvidenceAssembler:
    def __init__(self, store: EvidenceStore) -> None:
        self.store = store
        self._fence = _RequestFence()

    async def assemble(self, request: AssembleEvidenceRequest) -> AssembleEvidenceResult:
        deficiencies: list[DependencyFailure] = []
        failure = self._fence.check(request, "evidence_store")
        if failure:
            return AssembleEvidenceResult(deficiencies=(failure,))
        audience = request.audience
        if audience.failure:
            deficiencies.append(audience.failure)
        if (
            audience.source_version is None
            or audience.observed_at is None
            or audience.resolution_digest is None
        ):
            deficiencies.append(_failure("contact", "missing", "audience_evidence_incomplete"))
        maximum_age = datetime.timedelta(seconds=request.maximum_age_seconds)
        if request.logical_time - request.projection.observed_at > maximum_age:
            deficiencies.append(_failure("erp", "stale", "projection_stale"))
        if (
            audience.observed_at is not None
            and request.logical_time - audience.observed_at > maximum_age
        ):
            deficiencies.append(_failure("contact", "stale", "audience_stale"))
        if deficiencies:
            return AssembleEvidenceResult(deficiencies=tuple(deficiencies))

        assert audience.source_version is not None
        assert audience.observed_at is not None
        assert audience.resolution_digest is not None
        manifest = AssembledEvidenceManifest(
            subject=request.projection.subject,
            source_version=request.projection.source_version,
            source_observed_at=request.projection.observed_at,
            source_projection_digest=request.projection.projection_digest,
            audience_refs=audience.people,
            audience_source_version=audience.source_version,
            audience_observed_at=audience.observed_at,
            audience_resolution_digest=audience.resolution_digest,
            assembled_at=request.logical_time,
        )
        payload = manifest.model_dump(mode="json")
        put_values: dict[str, object] = {"request_id": request.request_id, "payload": payload}
        put_request = EvidenceStorePutRequest(
            request_id=request.request_id,
            request_fingerprint=request_fingerprint(put_values),
            payload=payload,
        )
        stored = await self.store.put(put_request)
        if stored.failure:
            return AssembleEvidenceResult(deficiencies=(stored.failure,))
        return AssembleEvidenceResult(manifest=manifest, artifact=stored.artifact)
