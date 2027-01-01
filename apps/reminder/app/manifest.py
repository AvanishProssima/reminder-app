from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ManifestMetadata(BaseModel):
    appId: str
    releaseId: str
    version: str
    artifactDigest: str
    publisher: str


class ResourceTypeDef(BaseModel):
    id: str
    schemaRef: str
    classifications: list[str] = Field(default_factory=list)
    profiles: list[str] = Field(default_factory=list)


class Capability(BaseModel):
    id: str
    kind: Literal["resource", "action"]
    effectClass: str
    inputSchemaRef: str
    outputSchemaRef: str
    purposes: list[str] = Field(default_factory=list)
    requiresApprovalClass: str = "none"


class EventTypeDef(BaseModel):
    id: str
    schemaRef: str
    partitionKey: str
    aggregateVersionField: str
    classifications: list[str] = Field(default_factory=list)


class AppManifest(BaseModel):
    """Reminder App Manifest payload (APP_PLATFORM_CONTRACTS.md §App Manifest).

    The signed envelope (digest + detached signature) wraps these bytes and is
    never part of the signed payload itself.
    """

    apiVersion: str
    kind: str = "AppManifestPayload"
    metadata: ManifestMetadata
    resourceTypes: list[ResourceTypeDef]
    capabilities: list[Capability]
    events: list[EventTypeDef]
    governanceControl: dict[str, list[str]]


REMINDER_MANIFEST = AppManifest(
    apiVersion="governed-workspace.io/app-manifest/v1",
    metadata=ManifestMetadata(
        appId="reminder",
        releaseId="apprel_reminder_0001",
        version="0.1.0",
        artifactDigest="sha256:m1-placeholder-replace-at-release",
        publisher="client-app-team",
    ),
    resourceTypes=[
        ResourceTypeDef(
            id="reminder.policy/v1",
            schemaRef="schema://reminder/policy/v1",
            classifications=["business-metadata"],
        ),
        ResourceTypeDef(
            id="reminder/v1",
            schemaRef="schema://reminder/v1",
            classifications=["business-metadata"],
        ),
        ResourceTypeDef(
            id="recipient-occurrence/v1",
            schemaRef="schema://reminder/recipient-occurrence/v1",
            classifications=["business-metadata"],
        ),
    ],
    capabilities=[
        Capability(
            id="reminder.evaluate/v1",
            kind="resource",
            effectClass="none",
            inputSchemaRef="schema://reminder/evaluate-request/v1",
            outputSchemaRef="schema://reminder/desired-plan/v1",
            purposes=["policy-evaluation"],
        ),
        Capability(
            id="reminder.reconcile/v1",
            kind="action",
            effectClass="app-internal-state",
            inputSchemaRef="schema://reminder/reconcile-request/v1",
            outputSchemaRef="schema://reminder/reconcile-outcome/v1",
            purposes=["policy-reconciliation"],
        ),
        Capability(
            id="reminder.policy.get/v1",
            kind="resource",
            effectClass="none",
            inputSchemaRef="schema://reminder/policy-get/v1",
            outputSchemaRef="schema://reminder/policy/v1",
        ),
        Capability(
            id="reminder.recipient-occurrence.get/v1",
            kind="resource",
            effectClass="none",
            inputSchemaRef="schema://reminder/occurrence-get/v1",
            outputSchemaRef="schema://reminder/recipient-occurrence/v1",
        ),
        Capability(
            id="reminder.policy.register/v1",
            kind="action",
            effectClass="app-internal-state",
            inputSchemaRef="schema://reminder/policy-release/v1",
            outputSchemaRef="schema://reminder/policy-release/v1",
            purposes=["policy-release"],
        ),
        Capability(
            id="reminder.recipient-occurrence.acknowledge/v1",
            kind="action",
            effectClass="app-internal-state",
            inputSchemaRef="schema://reminder/acknowledge-request/v1",
            outputSchemaRef="schema://reminder/acknowledge-result/v1",
            purposes=["business-acknowledgement"],
        ),
        Capability(
            id="reminder.acknowledge/v1",
            kind="action",
            effectClass="app-internal-state",
            inputSchemaRef="schema://reminder/acknowledgement-request/v1",
            outputSchemaRef="schema://reminder/acknowledgement-result/v1",
        ),
        Capability(
            id="reminder.automation.invoke/v1",
            kind="action",
            effectClass="app-internal-state",
            inputSchemaRef="schema://reminder/automation-invocation/v1",
            outputSchemaRef="schema://reminder/automation-outcome/v1",
        ),
        Capability(
            id="reminder.event.consume/v1",
            kind="action",
            effectClass="app-internal-state",
            inputSchemaRef="schema://reminder/channel-event-request/v1",
            outputSchemaRef="schema://reminder/event-consume-outcome/v1",
        ),
    ],
    events=[
        EventTypeDef(
            id="reminder.recipient-occurrence.planned/v1",
            schemaRef="event-schema://reminder/recipient-occurrence-planned/v1",
            partitionKey="recipientOccurrenceRef",
            aggregateVersionField="occurrenceVersion",
            classifications=["business-metadata"],
        ),
        EventTypeDef(
            id="reminder.recipient-occurrence.rescheduled/v1",
            schemaRef="event-schema://reminder/recipient-occurrence-rescheduled/v1",
            partitionKey="recipientOccurrenceRef",
            aggregateVersionField="occurrenceVersion",
            classifications=["business-metadata"],
        ),
        EventTypeDef(
            id="reminder.recipient-occurrence.cancelled/v1",
            schemaRef="event-schema://reminder/recipient-occurrence-cancelled/v1",
            partitionKey="recipientOccurrenceRef",
            aggregateVersionField="occurrenceVersion",
            classifications=["business-metadata"],
        ),
        EventTypeDef(
            id="reminder.recipient-occurrence.satisfied/v1",
            schemaRef="event-schema://reminder/recipient-occurrence-satisfied/v1",
            partitionKey="recipientOccurrenceRef",
            aggregateVersionField="occurrenceVersion",
            classifications=["business-metadata"],
        ),
        EventTypeDef(
            id="reminder.recipient-occurrence.escalation_evaluated/v1",
            schemaRef="event-schema://reminder/recipient-occurrence-escalation-evaluated/v1",
            partitionKey="recipientOccurrenceRef",
            aggregateVersionField="occurrenceVersion",
            classifications=["business-metadata"],
        ),
    ],
    governanceControl={
        "commandSchemaVersions": ["gov://reminder/control/v1"],
        "receiptSchemaVersions": ["gov://reminder/receipt/v1"],
        "operations": [
            "withdraw_access",
            "apply_hold",
            "release_hold",
            "inventory_owned_copies",
            "purge_owned_copies",
        ],
    },
)
