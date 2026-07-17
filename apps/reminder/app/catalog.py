from __future__ import annotations

from contracts.v1.canonical import digest
from contracts.v1.identifiers import ResourceReference
from contracts.v1.release import (
    ArtifactKind,
    AutomationBinding,
    EventTransitionTrigger,
    FieldScheduleTrigger,
    ImmutableArtifactReference,
    ImmutableReminderPolicy,
    ImmutableSuppressionCondition,
    PolicyRelease,
    validate_binding_release,
)


def _artifact(
    kind: ArtifactKind, artifact_id: str, payload: dict[str, object]
) -> ImmutableArtifactReference:
    return ImmutableArtifactReference(
        kind=kind,
        artifact_id=artifact_id,
        version=1,
        artifact_digest=digest({"artifact_id": artifact_id, "version": 1, **payload}),
    )


_PO_SUPPRESSIONS = ("APPROVED", "REJECTED", "DELETED")
_TENDER_SUPPRESSIONS = ("AWARDED", "CANCELLED", "NOT_AWARDED", "RETENDERED")
_LOA_SUPPRESSIONS = ("CLOSED", "CANCELLED")
_INDIA_WORKING_DAYS = ResourceReference(
    installation_id="erp",
    resource_type="erp.business-calendar/v1",
    resource_id="india-working-days",
)

_PO_TEMPLATE = _artifact(
    "message_template", "reminder.po-approval-pending.whatsapp", {"approval_status": "approved"}
)
_TENDER_TEMPLATE = _artifact(
    "message_template", "reminder.tender-due-date.whatsapp", {"approval_status": "approved"}
)
_LOA_TEMPLATE = _artifact(
    "message_template", "reminder.loa-warranty-expiry.whatsapp", {"approval_status": "approved"}
)
_EFFECT_ENVELOPE = _artifact(
    "effect_envelope",
    "reminder.whatsapp.explicit-ack",
    {
        "channel": "whatsapp",
        "max_send_attempts": 3,
        "prepared_intent_digest_required": True,
        "live_revalidation_required": True,
    },
)
_EXPLICIT_ACK = _artifact(
    "explicit_acknowledgement",
    "reminder.explicit-business-ack",
    {
        "completion_criterion": "business_acknowledgement",
        "single_use_nonce": True,
        "verified_sender_required": True,
        "free_text_allowed": False,
    },
)
_PO_SUPPRESSION_REF = _artifact(
    "suppression_rules", "reminder.po-terminal-statuses", {"status_in": _PO_SUPPRESSIONS}
)
_TENDER_SUPPRESSION_REF = _artifact(
    "suppression_rules",
    "reminder.tender-terminal-statuses",
    {"status_in": _TENDER_SUPPRESSIONS},
)
_LOA_SUPPRESSION_REF = _artifact(
    "suppression_rules", "reminder.loa-terminal-statuses", {"status_in": _LOA_SUPPRESSIONS}
)
_PO_ESCALATION = _artifact(
    "escalation_rules",
    "reminder.po-approval-unacknowledged",
    {"after_days": 1, "effect_on_original": "leaves_outstanding", "target": "project_role"},
)
_TENDER_ESCALATION = _artifact(
    "escalation_rules",
    "reminder.tender-due-unacknowledged",
    {"after_days": 1, "effect_on_original": "leaves_outstanding", "target": "project_role"},
)
_LOA_ESCALATION = _artifact(
    "escalation_rules",
    "reminder.loa-warranty-unacknowledged",
    {"after_days": 7, "effect_on_original": "leaves_outstanding", "target": "project_role"},
)

PO_APPROVAL_PENDING_RELEASE = PolicyRelease(
    policy_id="po-approval-pending",
    release_version=1,
    evaluator_policy=ImmutableReminderPolicy(
        policy_id="po-approval-pending",
        version=1,
        subject_resource_type="erp.purchase-order/v1",
        event_type="approval_pending",
        reminder_key_namespace="po",
        anchor_field="approvalRequestedAt",
        offset_days=1,
        direction="after",
        suppressions=(
            ImmutableSuppressionCondition(field="status", operator="in", values=_PO_SUPPRESSIONS),
        ),
    ),
    message_template_ref=_PO_TEMPLATE,
    effect_envelope_ref=_EFFECT_ENVELOPE,
    explicit_acknowledgement_ref=_EXPLICIT_ACK,
    suppression_rules_ref=_PO_SUPPRESSION_REF,
    escalation_rules_ref=_PO_ESCALATION,
)

TENDER_DUE_DATE_RELEASE = PolicyRelease(
    policy_id="tender-due-date",
    release_version=1,
    evaluator_policy=ImmutableReminderPolicy(
        policy_id="tender-due-date",
        version=1,
        subject_resource_type="erp.tender/v1",
        event_type="due_date",
        reminder_key_namespace="tender",
        anchor_field="dueDate",
        offset_days=7,
        direction="before",
        business_calendar_ref=_INDIA_WORKING_DAYS,
        suppressions=(
            ImmutableSuppressionCondition(
                field="status", operator="in", values=_TENDER_SUPPRESSIONS
            ),
        ),
    ),
    message_template_ref=_TENDER_TEMPLATE,
    effect_envelope_ref=_EFFECT_ENVELOPE,
    explicit_acknowledgement_ref=_EXPLICIT_ACK,
    suppression_rules_ref=_TENDER_SUPPRESSION_REF,
    escalation_rules_ref=_TENDER_ESCALATION,
)

LOA_WARRANTY_EXPIRY_RELEASE = PolicyRelease(
    policy_id="loa-warranty-expiry",
    release_version=1,
    evaluator_policy=ImmutableReminderPolicy(
        policy_id="loa-warranty-expiry",
        version=1,
        subject_resource_type="erp.loa/v1",
        event_type="warranty_expiry",
        reminder_key_namespace="loa",
        anchor_field="warrantyEndDate",
        offset_days=30,
        direction="before",
        business_calendar_ref=_INDIA_WORKING_DAYS,
        suppressions=(
            ImmutableSuppressionCondition(
                field="status", operator="in", values=_LOA_SUPPRESSIONS
            ),
        ),
    ),
    message_template_ref=_LOA_TEMPLATE,
    effect_envelope_ref=_EFFECT_ENVELOPE,
    explicit_acknowledgement_ref=_EXPLICIT_ACK,
    suppression_rules_ref=_LOA_SUPPRESSION_REF,
    escalation_rules_ref=_LOA_ESCALATION,
)

PO_APPROVAL_PENDING_BINDING = AutomationBinding(
    binding_id="erp.po.pending-approval",
    binding_version=1,
    release_ref=PO_APPROVAL_PENDING_RELEASE.reference(),
    trigger=EventTransitionTrigger(
        source_resource_type="erp.purchase-order/v1",
        status_field="status",
        to_value="PENDING_APPROVAL",
        anchor_field="approvalRequestedAt",
        sla_days=1,
        direction="after",
    ),
)

TENDER_DUE_DATE_BINDING = AutomationBinding(
    binding_id="erp.tender.due-date",
    binding_version=1,
    release_ref=TENDER_DUE_DATE_RELEASE.reference(),
    trigger=FieldScheduleTrigger(
        source_resource_type="erp.tender/v1",
        anchor_field="dueDate",
        offset_days=7,
        direction="before",
        fire_local_time="09:00",
        timezone="Asia/Kolkata",
        business_calendar_ref=_INDIA_WORKING_DAYS,
    ),
)

LOA_WARRANTY_EXPIRY_BINDING = AutomationBinding(
    binding_id="erp.loa.warranty-expiry",
    binding_version=1,
    release_ref=LOA_WARRANTY_EXPIRY_RELEASE.reference(),
    trigger=FieldScheduleTrigger(
        source_resource_type="erp.loa/v1",
        anchor_field="warrantyEndDate",
        offset_days=30,
        direction="before",
        fire_local_time="09:00",
        timezone="Asia/Kolkata",
        business_calendar_ref=_INDIA_WORKING_DAYS,
    ),
)

POLICY_RELEASES = (
    PO_APPROVAL_PENDING_RELEASE,
    TENDER_DUE_DATE_RELEASE,
    LOA_WARRANTY_EXPIRY_RELEASE,
)
AUTOMATION_BINDINGS = (
    PO_APPROVAL_PENDING_BINDING,
    TENDER_DUE_DATE_BINDING,
    LOA_WARRANTY_EXPIRY_BINDING,
)

PO_APPROVAL_PENDING_POLICY = PO_APPROVAL_PENDING_RELEASE.evaluator_policy.evaluator_input()
TENDER_DUE_DATE_POLICY = TENDER_DUE_DATE_RELEASE.evaluator_policy.evaluator_input()
LOA_WARRANTY_EXPIRY_POLICY = LOA_WARRANTY_EXPIRY_RELEASE.evaluator_policy.evaluator_input()

for _binding, _release in zip(AUTOMATION_BINDINGS, POLICY_RELEASES, strict=True):
    validate_binding_release(_binding, _release)
