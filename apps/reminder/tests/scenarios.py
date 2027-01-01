"""Scenario builders shared by the scheduling, workflow, and API tests.

One tender policy with two recipients and an escalation target: enough to exercise the
multi-recipient invariants (ADR 0030) and the escalation path (ADR 0094) without
repeating fixtures in every test module.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from apps.reminder.app.database.models import Occurrence
from apps.reminder.app.evaluator import evaluate
from apps.reminder.app.policies import register_release
from apps.reminder.app.scheduling import reconcile_plan
from contracts.v1.escalation import EscalationRule
from contracts.v1.evidence import EvaluateResult, EvaluationEvidenceBundle, SubjectProjection
from contracts.v1.identifiers import PersonReference
from contracts.v1.policy import ReminderPolicy, SuppressionCondition
from contracts.v1.policy_release import MessageTemplateRef, ReminderPolicyRelease
from contracts.v1.reconcile import ReconciliationOutcome

OBSERVED_AT = datetime.datetime(2026, 7, 16, 8, 0, tzinfo=datetime.UTC)
ASSEMBLED_AT = datetime.datetime(2026, 7, 16, 9, 0, tzinfo=datetime.UTC)

JAVED = PersonReference(installation_id="contact", resource_id="person_javed")
MEERA = PersonReference(installation_id="contact", resource_id="person_meera")
RAJAT = PersonReference(installation_id="contact", resource_id="person_rajat")
BOTH = (JAVED, MEERA)
ACK_WINDOW = datetime.timedelta(hours=48)


def tender_release(*, escalation: bool = True) -> ReminderPolicyRelease:
    return ReminderPolicyRelease(
        policy=ReminderPolicy(
            policy_id="tender-due-date",
            version=1,
            subject_resource_type="erp.tender/v1",
            event_type="due_date",
            reminder_key_namespace="tender",
            anchor_field="dueDate",
            offset_days=7,
            suppressions=[
                SuppressionCondition(field="status", operator="in", values=["AWARDED", "CANCELLED"])
            ],
        ),
        completion_criterion="business_acknowledgement",
        acknowledgement_window=ACK_WINDOW,
        template=MessageTemplateRef(template_id="tender_due_reminder", version=3),
        escalation=EscalationRule(rule_id="escalate-to-manager", version=1, target=RAJAT)
        if escalation
        else None,
    )


def tender(
    resource_id: str,
    *,
    due: str = "2026-09-15",
    status: str = "ACTIVE",
    audience: tuple[PersonReference, ...] = BOTH,
    source_version: int = 7,
) -> SubjectProjection:
    return SubjectProjection(
        installation_id="erp",
        resource_type="erp.tender/v1",
        resource_id=resource_id,
        source_version=source_version,
        observed_at=OBSERVED_AT,
        fields={"dueDate": due, "status": status},
        audience_refs=list(audience),
    )


def evidence_for(release: ReminderPolicyRelease, subjects: list[SubjectProjection]):
    return EvaluationEvidenceBundle(
        policy_id=release.policy.policy_id,
        policy_version=release.policy.version,
        evaluator_release="reminder.evaluator/v1.0.0",
        assembled_at=ASSEMBLED_AT,
        subjects=subjects,
        provenance_digest="sha256:upstream-0",
    )


@dataclass(frozen=True)
class AppliedPlan:
    evidence: EvaluationEvidenceBundle
    evaluation: EvaluateResult
    outcomes: ReconciliationOutcome
    occurrences: list[Occurrence]


async def apply_plan(
    session: AsyncSession, release: ReminderPolicyRelease, subjects: list[SubjectProjection]
) -> AppliedPlan:
    """Register the release, evaluate the subjects, reconcile, and schedule occurrences.

    The caller owns the transaction.
    """
    evidence = evidence_for(release, subjects)
    evaluation = evaluate(release.policy, evidence)
    await register_release(session, release)
    outcomes, occurrences = await reconcile_plan(session, evaluation.plan, evidence)
    return AppliedPlan(evidence, evaluation, outcomes, occurrences)
