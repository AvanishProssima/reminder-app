"""Occurrence scheduling: converge Recipient Occurrences to a reconciled plan.

Runs in the same transaction as ``reconcile``. Each active Recipient Obligation owns at
most one live occurrence. Re-applying the same plan is a no-op; a changed schedule
reschedules occurrences that are still pre-boundary and leaves any that already crossed
the Effect Boundary untouched (ADR 0092); an obligation that left the audience has its
occurrence cancelled. Every change stages its Lifecycle Event on the outbox.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.reminder.app.audit import append_outbox
from apps.reminder.app.database import as_utc
from apps.reminder.app.database.models import (
    Occurrence,
    RecipientObligation,
    Reminder,
)
from apps.reminder.app.evaluator import bundle_digest
from apps.reminder.app.materialize import materialize
from apps.reminder.app.occurrence import occurrence_event_payload
from apps.reminder.app.reconcile import reconcile
from contracts.v1.evidence import EvaluationEvidenceBundle
from contracts.v1.occurrence import RecipientOccurrenceState
from contracts.v1.plan import DesiredReminder, DesiredReminderPlan, compute_plan_digest
from contracts.v1.reconcile import ReconciliationOutcome

RULE_VERSION = "reminder.schedule/v1"

#: Occurrence states in which a schedule change may still be applied (ADR 0092).
RESCHEDULABLE = frozenset(
    {
        RecipientOccurrenceState.planned,
        RecipientOccurrenceState.scheduled,
        RecipientOccurrenceState.revalidating,
        RecipientOccurrenceState.ready,
    }
)
LIVE_STATES = RESCHEDULABLE


class PlanEvidenceMismatch(Exception):
    """The plan was not derived from the evidence bundle it was presented with."""


class PlanDigestMismatch(Exception):
    """The plan content no longer matches its own digest."""


def verify_plan(plan: DesiredReminderPlan, evidence: EvaluationEvidenceBundle) -> None:
    """Reject a plan that was tampered with or built from different evidence."""
    if plan.plan_digest != compute_plan_digest(plan):
        raise PlanDigestMismatch("plan digest does not match plan content")
    if plan.evidence_bundle_digest != bundle_digest(evidence):
        raise PlanEvidenceMismatch("plan was not evaluated from this evidence bundle")




async def reconcile_plan(
    session: AsyncSession, plan: DesiredReminderPlan, evidence: EvaluationEvidenceBundle
) -> tuple[ReconciliationOutcome, list[Occurrence]]:
    """Verify, reconcile, and converge occurrences. The caller commits."""
    verify_plan(plan, evidence)
    outcome = await reconcile(session, plan)
    occurrences = await schedule_from_plan(session, plan, evidence)
    for declaration in outcome.outcomes:
        if declaration.action == "cancelled":
            await cancel_for_reminder(session, plan.policy_id, declaration.reminder_key)
    return outcome, occurrences


async def cancel_for_reminder(session: AsyncSession, policy_id: str, reminder_key: str) -> None:
    """Cancel every live occurrence of a reminder reconcile has just cancelled."""
    reminder = (
        await session.execute(
            select(Reminder).where(
                Reminder.policy_id == policy_id,
                Reminder.reminder_key == reminder_key,
            )
        )
    ).scalar_one_or_none()
    if reminder is None:
        return
    live = (
        await session.execute(
            select(Occurrence).where(
                Occurrence.reminder_id == reminder.id,
                Occurrence.state.in_([s.value for s in LIVE_STATES]),
            )
        )
    ).scalars()
    for occurrence in live:
        await _cancel(session, occurrence)


def _source_versions(evidence: EvaluationEvidenceBundle) -> dict[tuple[str, str, str], int]:
    return {
        (s.installation_id, s.resource_type, s.resource_id): s.source_version
        for s in evidence.subjects
    }


def _materialize(desired: DesiredReminder, source_version: int):
    return materialize(
        desired.schedule,
        source_resource_version=source_version,
        rule_version=RULE_VERSION,
    )


async def schedule_from_plan(
    session: AsyncSession, plan: DesiredReminderPlan, evidence: EvaluationEvidenceBundle
) -> list[Occurrence]:
    """Bring each desired reminder's occurrences in line with its active obligations."""
    versions = _source_versions(evidence)
    scheduled: list[Occurrence] = []

    for desired in plan.desired:
        reminder = (
            await session.execute(
                select(Reminder).where(
                    Reminder.policy_id == plan.policy_id,
                    Reminder.reminder_key == desired.reminder_key,
                    Reminder.status == "active",
                )
            )
        ).scalar_one_or_none()
        if reminder is None:
            continue

        obligations = (
            await session.execute(
                select(RecipientObligation).where(
                    RecipientObligation.reminder_id == reminder.id
                )
            )
        ).scalars()
        source_version = versions.get(
            (
                desired.subject.installation_id,
                desired.subject.resource_type,
                desired.subject.resource_id,
            ),
            0,
        )
        fire = _materialize(desired, source_version)

        for obligation in obligations:
            occurrence = await _latest_occurrence(session, obligation.id)
            if occurrence is None:
                occurrence = await _create(session, desired, obligation, fire)
            elif occurrence.state not in LIVE_STATES:
                # Finished or already past the Effect Boundary: the plan change is
                # recorded on the reminder, but this occurrence keeps its committed
                # fire time (ADR 0092).
                scheduled.append(occurrence)
                continue
            elif _same_schedule(occurrence, desired, fire):
                scheduled.append(occurrence)
                continue
            else:
                occurrence = await _reschedule(session, occurrence, desired, fire)
            scheduled.append(occurrence)

        await _cancel_orphaned(session, reminder)
    return scheduled


async def _latest_occurrence(session: AsyncSession, obligation_id: str) -> Occurrence | None:
    result = await session.execute(
        select(Occurrence)
        .where(Occurrence.obligation_id == obligation_id)
        .order_by(Occurrence.schedule_version.desc())
    )
    return result.scalars().first()


def _same_schedule(occurrence: Occurrence, desired: DesiredReminder, fire) -> bool:
    return (
        occurrence.schedule_payload == desired.schedule.model_dump(mode="json")
        and occurrence.fire_at_utc is not None
        and as_utc(occurrence.fire_at_utc) == fire.fire_at_utc
    )


async def _create(
    session: AsyncSession, desired: DesiredReminder, obligation: RecipientObligation, fire
) -> Occurrence:
    occurrence = Occurrence(
        reminder_id=obligation.reminder_id,
        obligation_id=obligation.id,
        reminder_key=desired.reminder_key,
        policy_id=desired.policy_id,
        subject_installation_id=desired.subject.installation_id,
        subject_resource_type=desired.subject.resource_type,
        subject_resource_id=desired.subject.resource_id,
        person_installation_id=obligation.person_installation_id,
        person_resource_id=obligation.person_resource_id,
        schedule_version=1,
        schedule_payload=desired.schedule.model_dump(mode="json"),
        fire_at_utc=fire.fire_at_utc,
        materialization=fire.provenance.model_dump(mode="json"),
        state=RecipientOccurrenceState.scheduled.value,
        policy_version=desired.policy_version,
        version=1,
    )
    session.add(occurrence)
    await session.flush()
    await append_outbox(
        session,
        aggregate_type="recipient_occurrence",
        aggregate_id=occurrence.id,
        event_type="reminder.recipient-occurrence.planned/v1",
        payload=occurrence_event_payload(occurrence),
        version=occurrence.version,
    )
    return occurrence


async def _reschedule(
    session: AsyncSession, occurrence: Occurrence, desired: DesiredReminder, fire
) -> Occurrence:
    occurrence.schedule_version += 1
    occurrence.schedule_payload = desired.schedule.model_dump(mode="json")
    occurrence.fire_at_utc = fire.fire_at_utc
    occurrence.materialization = fire.provenance.model_dump(mode="json")
    occurrence.policy_version = desired.policy_version
    occurrence.version += 1
    await append_outbox(
        session,
        aggregate_type="recipient_occurrence",
        aggregate_id=occurrence.id,
        event_type="reminder.recipient-occurrence.rescheduled/v1",
        payload=occurrence_event_payload(occurrence),
        version=occurrence.version,
    )
    return occurrence




async def _cancel_orphaned(session: AsyncSession, reminder: Reminder) -> None:
    """Cancel live occurrences whose obligation reconcile has already cancelled."""
    orphaned = (
        await session.execute(
            select(Occurrence)
            .join(RecipientObligation, RecipientObligation.id == Occurrence.obligation_id)
            .where(
                Occurrence.reminder_id == reminder.id,
                RecipientObligation.status != "active",
                Occurrence.state.in_([s.value for s in LIVE_STATES]),
            )
        )
    ).scalars()
    for occurrence in orphaned:
        await _cancel(session, occurrence)


async def _cancel(session: AsyncSession, occurrence: Occurrence) -> None:
    occurrence.state = RecipientOccurrenceState.cancelled.value
    occurrence.version += 1
    await append_outbox(
        session,
        aggregate_type="recipient_occurrence",
        aggregate_id=occurrence.id,
        event_type="reminder.recipient-occurrence.cancelled/v1",
        payload=occurrence_event_payload(occurrence),
        version=occurrence.version,
    )


async def list_occurrences(session: AsyncSession, reminder_key: str) -> list[Occurrence]:
    result = await session.execute(
        select(Occurrence)
        .where(Occurrence.reminder_key == reminder_key)
        .order_by(Occurrence.person_resource_id, Occurrence.schedule_version)
    )
    return list(result.scalars())


