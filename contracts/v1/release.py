from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from contracts.v1.canonical import canonical_bytes, digest
from contracts.v1.identifiers import ResourceReference
from contracts.v1.policy import ReminderPolicy


class ImmutableSuppressionCondition(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    field: str
    operator: Literal["in", "not_in", "equals"]
    values: tuple[str, ...]


class ImmutableReminderPolicy(BaseModel):
    """Frozen release form of the evaluator's published v1 policy input."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1] = 1
    policy_id: str
    version: int = Field(ge=1)
    subject_resource_type: str
    event_type: str
    reminder_key_namespace: str
    anchor_field: str
    offset_days: int
    direction: Literal["before", "after"] = "before"
    fire_local_time: str = "09:00"
    timezone: str = "Asia/Kolkata"
    business_calendar_ref: ResourceReference | None = None
    channel: str = "whatsapp"
    suppressions: tuple[ImmutableSuppressionCondition, ...] = ()

    def evaluator_input(self) -> ReminderPolicy:
        return ReminderPolicy.model_validate(self.model_dump(mode="json"))


ArtifactKind = Literal[
    "message_template",
    "effect_envelope",
    "explicit_acknowledgement",
    "suppression_rules",
    "escalation_rules",
]


class ImmutableArtifactReference(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: ArtifactKind
    artifact_id: str
    version: int = Field(ge=1)
    artifact_digest: str


class PolicyRelease(BaseModel):
    """Immutable policy data, independent of installation and enablement configuration."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1] = 1
    policy_id: str
    release_version: int = Field(ge=1)
    evaluator_policy: ImmutableReminderPolicy
    message_template_ref: ImmutableArtifactReference
    effect_envelope_ref: ImmutableArtifactReference
    explicit_acknowledgement_ref: ImmutableArtifactReference
    suppression_rules_ref: ImmutableArtifactReference
    escalation_rules_ref: ImmutableArtifactReference

    @model_validator(mode="after")
    def identity_matches_policy(self) -> PolicyRelease:
        if (
            self.policy_id != self.evaluator_policy.policy_id
            or self.release_version != self.evaluator_policy.version
        ):
            raise ValueError("release identity must match its evaluator policy identity")
        expected_kinds = {
            "message_template_ref": "message_template",
            "effect_envelope_ref": "effect_envelope",
            "explicit_acknowledgement_ref": "explicit_acknowledgement",
            "suppression_rules_ref": "suppression_rules",
            "escalation_rules_ref": "escalation_rules",
        }
        for field_name, expected_kind in expected_kinds.items():
            if getattr(self, field_name).kind != expected_kind:
                raise ValueError(f"{field_name} must reference {expected_kind}")
        return self

    def canonical_bytes(self) -> bytes:
        return canonical_bytes(self.model_dump(mode="json"))

    def content_digest(self) -> str:
        return digest(self.model_dump(mode="json"))

    def reference(self) -> PolicyReleaseReference:
        return PolicyReleaseReference(
            policy_id=self.policy_id,
            release_version=self.release_version,
            release_digest=self.content_digest(),
        )


class PolicyReleaseReference(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    policy_id: str
    release_version: int = Field(ge=1)
    release_digest: str


class EventTransitionTrigger(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    trigger_type: Literal["event_transition"] = "event_transition"
    source_resource_type: str
    status_field: str
    to_value: str
    anchor_field: str
    sla_days: int = Field(ge=0)
    direction: Literal["before", "after"]


class FieldScheduleTrigger(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    trigger_type: Literal["field_schedule"] = "field_schedule"
    source_resource_type: str
    anchor_field: str
    offset_days: int = Field(ge=0)
    direction: Literal["before", "after"]
    fire_local_time: str
    timezone: str
    business_calendar_ref: ResourceReference


AutomationTrigger = Annotated[
    EventTransitionTrigger | FieldScheduleTrigger,
    Field(discriminator="trigger_type"),
]


class AutomationBinding(BaseModel):
    """Immutable trigger configuration selecting, but never embedding, one release."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1] = 1
    binding_id: str
    binding_version: int = Field(ge=1)
    release_ref: PolicyReleaseReference
    trigger: AutomationTrigger

    def canonical_bytes(self) -> bytes:
        return canonical_bytes(self.model_dump(mode="json"))

    def content_digest(self) -> str:
        return digest(self.model_dump(mode="json"))


def validate_binding_release(binding: AutomationBinding, release: PolicyRelease) -> None:
    """Fail closed when a binding drifts from the immutable release it selects."""

    if binding.release_ref != release.reference():
        raise ValueError("binding release reference does not match the selected release")

    policy = release.evaluator_policy
    trigger = binding.trigger
    if trigger.source_resource_type != policy.subject_resource_type:
        raise ValueError("binding source resource type does not match release policy")
    if trigger.anchor_field != policy.anchor_field or trigger.direction != policy.direction:
        raise ValueError("binding schedule does not match release policy")
    offset = (
        trigger.sla_days if isinstance(trigger, EventTransitionTrigger) else trigger.offset_days
    )
    if offset != policy.offset_days:
        raise ValueError("binding offset does not match release policy")
    if isinstance(trigger, FieldScheduleTrigger) and (
        trigger.fire_local_time != policy.fire_local_time or trigger.timezone != policy.timezone
    ):
        raise ValueError("binding local schedule does not match release policy")
