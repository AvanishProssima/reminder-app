"""Idempotent Reminder Reconciliation (ADR 0025/0089).

Converges Reminder and Recipient Obligation state to match a Desired Reminder Plan,
keyed by stable Reminder Key. Repeated reconcile with the same plan is a no-op; a
no-longer-desired reminder is cancelled. State changes and their Lifecycle Events
commit in the same transaction (the caller commits the session).
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.reminder.app.audit import append_outbox
from apps.reminder.app.database.models import RecipientObligation, Reminder
from contracts.v1.canonical import digest
from contracts.v1.identifiers import PersonReference, ResourceReference
from contracts.v1.plan import DesiredReminderPlan
from contracts.v1.reconcile import DeclarationOutcome, ReconciliationOutcome


async def reconcile(
    session: AsyncSession,
    plan: DesiredReminderPlan,
    *,
    scope_subject: ResourceReference | None = None,
) -> ReconciliationOutcome:
    desired_by_key = {d.reminder_key: d for d in plan.desired}

    existing_query = select(Reminder).where(Reminder.policy_id == plan.policy_id)
    if scope_subject is not None:
        existing_query = existing_query.where(
            Reminder.subject_installation_id == scope_subject.installation_id,
            Reminder.subject_resource_type == scope_subject.resource_type,
            Reminder.subject_resource_id == scope_subject.resource_id,
        )
    existing_result = await session.execute(existing_query)
    existing_by_key = {row.reminder_key: row for row in existing_result.scalars()}

    outcomes: list[DeclarationOutcome] = []

    for key, desired in desired_by_key.items():
        new_digest = digest(desired.model_dump(mode="json"))
        existing = existing_by_key.get(key)

        if existing is not None:
            if existing.desired_digest == new_digest and existing.status == "active":
                outcomes.append(DeclarationOutcome(reminder_key=key, action="unchanged"))
                continue
            existing.desired_digest = new_digest
            existing.status = "active"
            existing.policy_version = plan.policy_version
            existing.event_type = desired.event_type
            existing.schedule_payload = desired.schedule.model_dump(mode="json")
            existing.version += 1
            await _reconcile_obligations(session, existing, desired.audience)
            await append_outbox(
                session,
                aggregate_type="reminder",
                aggregate_id=existing.id,
                event_type="reminder.rescheduled/v1",
                payload={"reminder_key": key, "version": int(existing.version)},
                version=int(existing.version),
            )
            outcomes.append(DeclarationOutcome(reminder_key=key, action="updated"))
        else:
            reminder = Reminder(
                policy_id=plan.policy_id,
                policy_version=plan.policy_version,
                reminder_key=key,
                event_type=desired.event_type,
                subject_installation_id=desired.subject.installation_id,
                subject_resource_type=desired.subject.resource_type,
                subject_resource_id=desired.subject.resource_id,
                schedule_payload=desired.schedule.model_dump(mode="json"),
                desired_digest=new_digest,
                status="active",
                version=1,
            )
            session.add(reminder)
            await session.flush()
            await _reconcile_obligations(session, reminder, desired.audience)
            await append_outbox(
                session,
                aggregate_type="reminder",
                aggregate_id=reminder.id,
                event_type="reminder.planned/v1",
                payload={"reminder_key": key, "version": 1},
                version=1,
            )
            outcomes.append(DeclarationOutcome(reminder_key=key, action="created"))

    for key, existing in existing_by_key.items():
        if key not in desired_by_key and existing.status == "active":
            existing.status = "cancelled"
            existing.version += 1
            obl_result = await session.execute(
                select(RecipientObligation).where(
                    RecipientObligation.reminder_id == existing.id,
                    RecipientObligation.status == "active",
                )
            )
            for obligation in obl_result.scalars():
                obligation.status = "cancelled"
                obligation.version += 1
            await append_outbox(
                session,
                aggregate_type="reminder",
                aggregate_id=existing.id,
                event_type="reminder.cancelled/v1",
                payload={"reminder_key": key, "version": int(existing.version)},
                version=int(existing.version),
            )
            outcomes.append(DeclarationOutcome(reminder_key=key, action="cancelled"))

    outcomes.sort(key=lambda o: (o.action, o.reminder_key))
    return ReconciliationOutcome(
        policy_id=plan.policy_id,
        plan_digest=plan.plan_digest,
        outcomes=outcomes,
        created=sum(1 for o in outcomes if o.action == "created"),
        updated=sum(1 for o in outcomes if o.action == "updated"),
        unchanged=sum(1 for o in outcomes if o.action == "unchanged"),
        cancelled=sum(1 for o in outcomes if o.action == "cancelled"),
    )


async def _reconcile_obligations(
    session: AsyncSession, reminder: Reminder, audience: list[PersonReference]
) -> None:
    result = await session.execute(
        select(RecipientObligation).where(RecipientObligation.reminder_id == reminder.id)
    )
    existing = {ob.person_resource_id: ob for ob in result.scalars()}
    desired_persons = {p.resource_id: p for p in audience}

    for person_id, person in desired_persons.items():
        if person_id not in existing:
            session.add(
                RecipientObligation(
                    reminder_id=reminder.id,
                    person_installation_id=person.installation_id,
                    person_resource_id=person.resource_id,
                    status="active",
                    version=1,
                )
            )
        elif existing[person_id].status != "active":
            existing[person_id].status = "active"
            existing[person_id].version += 1

    for person_id, obligation in existing.items():
        if person_id not in desired_persons and obligation.status == "active":
            obligation.status = "cancelled"
            obligation.version += 1
