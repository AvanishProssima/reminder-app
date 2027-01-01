from __future__ import annotations

import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from contracts.v1.acknowledgement import (
    AcknowledgementIdentityProof,
    ExplicitAcknowledgementAction,
)
from contracts.v1.canonical import digest
from contracts.v1.channel import ChannelMessageEvent, EffectReceipt, RenderedMessageIntent
from contracts.v1.identifiers import PersonReference, ResourceReference
from contracts.v1.release import ImmutableArtifactReference

DependencyFailureCode = Literal["missing", "stale", "invalid", "unavailable", "conflict"]


class DependencyFailure(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    code: DependencyFailureCode
    dependency: Literal["erp", "contact", "whatsapp", "evidence_store", "event_backbone", "gateway"]
    reason: str
    retryable: bool = False


class FingerprintedRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    request_id: str
    request_fingerprint: str

    def expected_fingerprint(self) -> str:
        values = self.model_dump(mode="json", exclude={"request_fingerprint"})
        return digest(values)

    def fingerprint_is_valid(self) -> bool:
        return self.request_fingerprint == self.expected_fingerprint()


class ERPProjectionReadRequest(FingerprintedRequest):
    subject: ResourceReference
    required_fields: tuple[str, ...]
    logical_time: datetime.datetime
    maximum_age_seconds: int = Field(gt=0)


class ERPProjectionEvidence(BaseModel):
    """Reference/version metadata only; operational fields remain in ERP/Evidence Store."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    subject: ResourceReference
    source_version: int = Field(ge=1)
    observed_at: datetime.datetime
    projection_digest: str


class ERPProjectionReadResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    evidence: ERPProjectionEvidence | None = None
    failure: DependencyFailure | None = None


class ERPAuthoritativeProjectionReadRequest(FingerprintedRequest):
    """Governed projection read used by Automation intake and gap recovery."""

    subject: ResourceReference
    required_fields: tuple[str, ...]
    logical_time: datetime.datetime
    maximum_age_seconds: int = Field(gt=0)
    minimum_source_version: int | None = Field(default=None, ge=1)


class ERPAuthoritativeProjection(BaseModel):
    """Transient operational fields plus evidence metadata; never persisted by Reminder."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    evidence: ERPProjectionEvidence
    fields: dict[str, JsonValue]


class ERPAuthoritativeProjectionReadResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    projection: ERPAuthoritativeProjection | None = None
    failure: DependencyFailure | None = None


class ERPLiveRevalidationRequest(FingerprintedRequest):
    subject: ResourceReference
    expected_source_version: int = Field(ge=1)
    schedule_digest: str
    logical_time: datetime.datetime


class ERPLiveRevalidationResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    eligible: bool | None = None
    source_version: int | None = None
    observed_at: datetime.datetime | None = None
    revalidation_digest: str | None = None
    failure: DependencyFailure | None = None


class ContactAudienceRequest(FingerprintedRequest):
    subject: ResourceReference
    selector_digest: str
    logical_time: datetime.datetime
    maximum_age_seconds: int = Field(gt=0)


class ContactAudienceResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    people: tuple[PersonReference, ...] = ()
    source_version: int | None = None
    observed_at: datetime.datetime | None = None
    resolution_digest: str | None = None
    failure: DependencyFailure | None = None


class ContactChannelEligibilityRequest(FingerprintedRequest):
    person: PersonReference
    channel: Literal["whatsapp"] = "whatsapp"
    occurrence_id: str
    logical_time: datetime.datetime


class ContactChannelEligibilityResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    eligible: bool | None = None
    address_grant_ref: str | None = None
    eligibility_digest: str | None = None
    failure: DependencyFailure | None = None


class ContactIdentityProofRequest(FingerprintedRequest):
    provider_identity_ref: str
    occurrence_id: str
    logical_time: datetime.datetime


class ContactIdentityProofResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    proof: AcknowledgementIdentityProof | None = None
    failure: DependencyFailure | None = None


class WhatsAppPrepareRequest(FingerprintedRequest):
    occurrence_id: str
    recipient: PersonReference
    subject: ResourceReference
    template_ref: ImmutableArtifactReference
    address_grant_ref: str
    action_digest: str
    logical_time: datetime.datetime


class WhatsAppPrepareResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    intent: RenderedMessageIntent | None = None
    failure: DependencyFailure | None = None


class WhatsAppSendRequest(FingerprintedRequest):
    occurrence_id: str
    recipient: PersonReference
    intent_digest: str
    prepared_message_ref: str
    invocation_id: str
    logical_time: datetime.datetime


class WhatsAppSendResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    receipt: EffectReceipt | None = None
    failure: DependencyFailure | None = None


class WhatsAppReconcileRequest(FingerprintedRequest):
    invocation_id: str
    logical_time: datetime.datetime


class WhatsAppReconcileResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    receipt: EffectReceipt | None = None
    failure: DependencyFailure | None = None


class WhatsAppNormalizeEventRequest(FingerprintedRequest):
    provider_event_ref: str
    occurrence_id: str
    provider_message_ref: str
    kind: Literal["provider_accepted", "delivered", "read", "failed"]
    observed_at: datetime.datetime


class WhatsAppNormalizeEventResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    event: ChannelMessageEvent | None = None
    failure: DependencyFailure | None = None


class WhatsAppExplicitActionRequest(FingerprintedRequest):
    provider_action_ref: str
    occurrence_id: str
    nonce: str
    action_digest: str
    expires_at: datetime.datetime
    observed_at: datetime.datetime


class WhatsAppExplicitActionResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    action: ExplicitAcknowledgementAction | None = None
    provider_identity_ref: str | None = None
    failure: DependencyFailure | None = None


class EvidenceArtifactReference(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    evidence_digest: str
    media_type: Literal["application/json"] = "application/json"
    size_bytes: int = Field(ge=0)


class EvidenceStorePutRequest(FingerprintedRequest):
    payload: dict[str, JsonValue]


class EvidenceStorePutResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    artifact: EvidenceArtifactReference | None = None
    failure: DependencyFailure | None = None


class EvidenceStoreGetRequest(FingerprintedRequest):
    evidence_digest: str


class EvidenceStoreGetResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    payload: dict[str, JsonValue] | None = None
    artifact: EvidenceArtifactReference | None = None
    failure: DependencyFailure | None = None


class EventEnvelope(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    event_id: str
    event_type: str
    aggregate: ResourceReference
    aggregate_version: int = Field(ge=1)
    occurred_at: datetime.datetime
    published_at: datetime.datetime
    payload_evidence_digest: str

    def content_digest(self) -> str:
        return digest(self.model_dump(mode="json"))


class EventPublishRequest(FingerprintedRequest):
    envelope: EventEnvelope


class EventPublishResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    accepted: bool
    envelope_digest: str | None = None
    failure: DependencyFailure | None = None


class EventDelivery(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    delivery_id: str
    envelope: EventEnvelope
    delivery_attempt: int = Field(ge=1)


class GatewayTokenClaims(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    issuer: str
    audience: str
    installation_id: str
    capabilities: tuple[str, ...]
    issued_at: datetime.datetime
    expires_at: datetime.datetime


class GatewayInvocationRequest(FingerprintedRequest):
    invocation_id: str
    token_digest: str
    required_capability: str
    installation_id: str
    logical_time: datetime.datetime


class GatewayInvocationResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    authorized: bool
    replay: bool = False
    failure: DependencyFailure | None = None


class AssembledEvidenceManifest(BaseModel):
    """Reminder-safe evidence index containing no neighboring-App operational truth."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    subject: ResourceReference
    source_version: int
    source_observed_at: datetime.datetime
    source_projection_digest: str
    audience_refs: tuple[PersonReference, ...]
    audience_source_version: int
    audience_observed_at: datetime.datetime
    audience_resolution_digest: str
    assembled_at: datetime.datetime

    def content_digest(self) -> str:
        return digest(self.model_dump(mode="json"))


class AssembleEvidenceRequest(FingerprintedRequest):
    projection: ERPProjectionEvidence
    audience: ContactAudienceResult
    logical_time: datetime.datetime
    maximum_age_seconds: int = Field(gt=0)


class AssembleEvidenceResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    manifest: AssembledEvidenceManifest | None = None
    artifact: EvidenceArtifactReference | None = None
    deficiencies: tuple[DependencyFailure, ...] = ()
