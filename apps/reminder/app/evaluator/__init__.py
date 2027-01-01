"""The Reminder Policy Evaluator.

Pure and deterministic (ADR 0086/0087/0089): given an immutable Reminder Policy
version and an immutable Evaluation Evidence Bundle, it produces a content-addressed
Desired Reminder Plan. It performs no I/O, reads no clock, and queries no other App.
"""

from __future__ import annotations

import datetime

from contracts.v1.canonical import digest
from contracts.v1.evidence import (
    EvaluateResult,
    EvaluationEvidenceBundle,
    EvidenceDeficiency,
)
from contracts.v1.identifiers import ResourceReference
from contracts.v1.plan import (
    DesiredReminder,
    DesiredReminderPlan,
    ScheduleIntent,
    compute_plan_digest,
)
from contracts.v1.policy import ReminderPolicy

#: Bumped on any intentional logic change so plan digests change deliberately.
EVALUATOR_RELEASE = "reminder.evaluator/v1.0.0"


def _reminder_key(policy: ReminderPolicy, resource_id: str) -> str:
    return f"{policy.reminder_key_namespace}:{resource_id}:{policy.event_type}"


def _parse_anchor(value: object) -> datetime.date | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.date.fromisoformat(value[:10])
    except ValueError:
        return None


def bundle_digest(bundle: EvaluationEvidenceBundle) -> str:
    """Digest the bundle with subjects in canonical order.

    Subjects are gathered in parallel, so their order is not meaningful;
    canonicalizing before digesting keeps the plan identity stable regardless of
    prefetch ordering (a determinism requirement, ADR 0089).
    """
    data = bundle.model_dump(mode="json")
    data["subjects"] = sorted(
        data["subjects"],
        key=lambda s: (
            s.get("installation_id", ""),
            s.get("resource_type", ""),
            s.get("resource_id", ""),
        ),
    )
    return digest(data)


def is_suppressed(policy: ReminderPolicy, subject_fields: dict[str, object]) -> bool:
    """The one definition of "this subject is suppressed". Live revalidation (ADR 0031)
    must agree with evaluation, so both import this rather than re-deriving it."""
    for cond in policy.suppressions:
        actual = subject_fields.get(cond.field)
        if cond.operator == "in" and actual in cond.values:
            return True
        if cond.operator == "not_in" and actual not in cond.values:
            return True
        if cond.operator == "equals" and cond.values and actual == cond.values[0]:
            return True
    return False


def evaluate(policy: ReminderPolicy, bundle: EvaluationEvidenceBundle) -> EvaluateResult:
    desired: list[DesiredReminder] = []
    removed: list[str] = []
    deficiencies: list[EvidenceDeficiency] = []
    explanations: list[str] = []

    for subject in bundle.subjects:
        if subject.resource_type != policy.subject_resource_type:
            continue

        ref = ResourceReference(
            installation_id=subject.installation_id,
            resource_type=subject.resource_type,
            resource_id=subject.resource_id,
        )

        if is_suppressed(policy, subject.fields):
            key = _reminder_key(policy, subject.resource_id)
            removed.append(key)
            explanations.append(f"{subject.resource_id}: suppressed by policy")
            continue

        anchor = subject.fields.get(policy.anchor_field)
        if anchor is None:
            deficiencies.append(
                EvidenceDeficiency(
                    subject=ref,
                    code="missing_anchor",
                    detail=f"field '{policy.anchor_field}' absent",
                )
            )
            continue
        if _parse_anchor(anchor) is None:
            deficiencies.append(
                EvidenceDeficiency(
                    subject=ref,
                    code="invalid_anchor",
                    detail=f"field '{policy.anchor_field}' is not a date: {anchor!r}",
                )
            )
            continue
        if not subject.audience_refs:
            deficiencies.append(
                EvidenceDeficiency(
                    subject=ref,
                    code="empty_audience",
                    detail="no resolved recipients",
                )
            )
            continue

        desired.append(
            DesiredReminder(
                reminder_key=_reminder_key(policy, subject.resource_id),
                policy_id=policy.policy_id,
                policy_version=policy.version,
                subject=ref,
                event_type=policy.event_type,
                audience=list(subject.audience_refs),
                schedule=ScheduleIntent(
                    anchor_field=policy.anchor_field,
                    anchor_value=str(anchor),
                    offset_days=policy.offset_days,
                    direction=policy.direction,
                    fire_local_time=policy.fire_local_time,
                    timezone=policy.timezone,
                    business_calendar_ref=policy.business_calendar_ref,
                ),
                evidence_digest=digest(subject.model_dump(mode="json")),
                explanation=f"{policy.event_type} for {subject.resource_id}",
            )
        )

    desired.sort(key=lambda d: d.reminder_key)

    plan = DesiredReminderPlan(
        schema_version=1,
        policy_id=policy.policy_id,
        policy_version=policy.version,
        evaluator_release=EVALUATOR_RELEASE,
        evidence_bundle_digest=bundle_digest(bundle),
        desired=desired,
        removed=sorted(set(removed)),
        unchanged=[],
        explanations=explanations,
        plan_digest="",
    )
    plan.plan_digest = compute_plan_digest(plan)
    return EvaluateResult(plan=plan, deficiencies=deficiencies)
