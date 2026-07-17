"""Transactional application service for durable Recipient Occurrences."""

from __future__ import annotations

import datetime
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.reminder.app import occurrence as fsm
from apps.reminder.app.audit import append_outbox
from apps.reminder.app.database.models import (
    RecipientObligation,
    RecipientOccurrenceRecord,
    Reminder,
)
from apps.reminder.app.dependencies import EvidenceStore
from apps.reminder.app.governance import assert_access_allowed
from contracts.v1.canonical import digest
from contracts.v1.identifiers import PersonReference, ResourceReference
from contracts.v1.occurrence import (
    MaterializationProvenance,
    MaterializedFire,
    RecipientOccurrence,
    RecipientOccurrenceState,
)
from contracts.v1.orchestration import RecipientOccurrenceRef, StartOccurrenceRequest
from contracts.v1.plan import ScheduleIntent


def occurrence_id_for(reminder_key: str, obligation_id: str) -> str:
    """Return the stable identity for the single non-recurring M8 occurrence slot."""
    identity = digest({"obligation_id": obligation_id, "reminder_key": reminder_key})
    return f"recipient-occurrence:{identity.removeprefix('sha256:')}"


def _utc(value: datetime.datetime) -> datetime.datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=datetime.UTC)
    return value.astimezone(datetime.UTC)


def _target(reminder: Reminder) -> ResourceReference:
    return ResourceReference(
        installation_id=reminder.subject_installation_id,
        resource_type=reminder.subject_resource_type,
        resource_id=reminder.subject_resource_id,
    )


def _domain(record: RecipientOccurrenceRecord, reminder: Reminder) -> RecipientOccurrence:
    return RecipientOccurrence(
        id=record.occurrence_id,
        reminder_key=reminder.reminder_key,
        obligation_id=record.obligation_id,
        state=RecipientOccurrenceState(record.state),
        fire_at_utc=record.fire_at_utc,
        materialization=MaterializationProvenance.model_validate(record.materialization_payload),
        rendered_intent_digest=record.rendered_intent_digest,
        delivery_invocation_id=record.delivery_invocation_id,
        effect_boundary_at=record.effect_boundary_at,
        version=int(record.version),
    )


def _project(record: RecipientOccurrenceRecord, occurrence: RecipientOccurrence) -> None:
    record.state = occurrence.state.value
    record.version = occurrence.version
    record.fire_at_utc = occurrence.fire_at_utc  # type: ignore[assignment]
    record.materialization_payload = occurrence.materialization.model_dump(mode="json")  # type: ignore[union-attr]
    record.rendered_intent_digest = occurrence.rendered_intent_digest
    record.delivery_invocation_id = occurrence.delivery_invocation_id
    record.effect_boundary_at = occurrence.effect_boundary_at


def _request(
    record: RecipientOccurrenceRecord,
    reminder: Reminder,
    obligation: RecipientObligation,
) -> StartOccurrenceRequest:
    provenance = MaterializationProvenance.model_validate(record.materialization_payload)
    return StartOccurrenceRequest(
        occurrence=RecipientOccurrenceRef(
            occurrence_id=record.occurrence_id,
            reminder_key=reminder.reminder_key,
            obligation_id=obligation.id,
            subject=_target(reminder),
            recipient=PersonReference(
                installation_id=obligation.person_installation_id,
                resource_id=obligation.person_resource_id,
            ),
            schedule=ScheduleIntent.model_validate(record.schedule_payload),
        ),
        fire_at_utc=record.fire_at_utc,
        provenance=provenance,
        completion_criterion=record.completion_criterion,
    )


async def create_scheduled_occurrence(
    session: AsyncSession,
    *,
    reminder_id: str,
    obligation_id: str,
    materialized: MaterializedFire,
    policy_digest: str,
    evidence_digest: str,
    evidence_store: EvidenceStore,
    completion_criterion: str = "business_acknowledgement",
) -> RecipientOccurrenceRecord:
    """Stage the occurrence and Lifecycle Event atomically on the caller session."""
    reminder = (
        await session.execute(select(Reminder).where(Reminder.id == reminder_id))
    ).scalar_one()
    obligation = (
        await session.execute(
            select(RecipientObligation).where(
                RecipientObligation.id == obligation_id,
                RecipientObligation.reminder_id == reminder_id,
            )
        )
    ).scalar_one()
    await assert_access_allowed(session, _target(reminder))
    occurrence_id = occurrence_id_for(reminder.reminder_key, obligation.id)
    existing = (
        await session.execute(
            select(RecipientOccurrenceRecord).where(
                RecipientOccurrenceRecord.occurrence_id == occurrence_id
            )
        )
    ).scalar_one_or_none()
    materialization_payload = materialized.provenance.model_dump(mode="json")
    if existing is not None:
        if (
            existing.reminder_id == reminder_id
            and existing.obligation_id == obligation_id
            and _utc(existing.fire_at_utc) == _utc(materialized.fire_at_utc)
            and existing.materialization_payload == materialization_payload
            and existing.policy_digest == policy_digest
            and existing.evidence_digest == evidence_digest
            and existing.completion_criterion == completion_criterion
        ):
            return existing
        raise ValueError("occurrence identity already exists with different inputs")

    occurrence = fsm.schedule_occurrence(
        RecipientOccurrence(
            id=occurrence_id,
            reminder_key=reminder.reminder_key,
            obligation_id=obligation.id,
        ),
        materialized.fire_at_utc,
        materialized.provenance,
    )
    record = RecipientOccurrenceRecord(
        occurrence_id=occurrence_id,
        reminder_id=reminder.id,
        obligation_id=obligation.id,
        schedule_payload=reminder.schedule_payload,
        materialization_payload=materialization_payload,
        fire_at_utc=materialized.fire_at_utc,
        policy_digest=policy_digest,
        evidence_digest=evidence_digest,
        completion_criterion=completion_criterion,
        state=occurrence.state.value,
        version=occurrence.version,
    )
    session.add(record)
    await _lifecycle(session, record, "scheduled")
    return record


async def reschedule_occurrence(
    session: AsyncSession,
    occurrence_id: str,
    materialized: MaterializedFire,
    *,
    evidence_digest: str,
    evidence_store: EvidenceStore,
) -> RecipientOccurrenceRecord:
    record, reminder, obligation = await _load(session, occurrence_id)
    await assert_access_allowed(session, _target(reminder))
    occurrence = fsm.reschedule(
        _domain(record, reminder), materialized.fire_at_utc, materialized.provenance
    )
    _project(record, occurrence)
    record.evidence_digest = evidence_digest
    await _lifecycle(session, record, "rescheduled")
    return record


async def cancel_occurrence(
    session: AsyncSession, occurrence_id: str, *, terminal_at: datetime.datetime
) -> RecipientOccurrenceRecord:
    record, reminder, _ = await _load(session, occurrence_id)
    await assert_access_allowed(session, _target(reminder))
    _project(record, fsm.cancel(_domain(record, reminder)))
    record.terminal_at = terminal_at
    await _lifecycle(session, record, "cancelled")
    return record


async def advance_occurrence(
    session: AsyncSession,
    occurrence_id: str,
    transition: Callable[[RecipientOccurrence], RecipientOccurrence],
    event: str,
) -> RecipientOccurrenceRecord:
    """Persist a non-parameterized pure FSM transition for application coordinators."""
    record, reminder, _ = await _load(session, occurrence_id)
    await assert_access_allowed(session, _target(reminder))
    before = int(record.version)
    _project(record, transition(_domain(record, reminder)))
    if int(record.version) != before:
        await _lifecycle(session, record, event)
    return record


async def cross_effect_boundary(
    session: AsyncSession,
    occurrence_id: str,
    *,
    intent_digest: str,
    invocation_id: str,
    boundary_at: datetime.datetime,
) -> RecipientOccurrenceRecord:
    record, reminder, _ = await _load(session, occurrence_id)
    await assert_access_allowed(session, _target(reminder))
    before = int(record.version)
    occurrence = fsm.begin_delivery(
        _domain(record, reminder), intent_digest, invocation_id, boundary_at
    )
    _project(record, occurrence)
    if int(record.version) != before:
        await _lifecycle(session, record, "effect_releasing")
    return record


async def _load(
    session: AsyncSession, occurrence_id: str
) -> tuple[RecipientOccurrenceRecord, Reminder, RecipientObligation]:
    record = (
        await session.execute(
            select(RecipientOccurrenceRecord).where(
                RecipientOccurrenceRecord.occurrence_id == occurrence_id
            )
        )
    ).scalar_one()
    reminder = (
        await session.execute(select(Reminder).where(Reminder.id == record.reminder_id))
    ).scalar_one()
    obligation = (
        await session.execute(
            select(RecipientObligation).where(RecipientObligation.id == record.obligation_id)
        )
    ).scalar_one()
    return record, reminder, obligation


async def load_start_request(
    session: AsyncSession, occurrence_id: str
) -> StartOccurrenceRequest:
    """Reconstruct orchestration input through the governed Reminder-owned read."""
    record, reminder, obligation = await _load(session, occurrence_id)
    await assert_access_allowed(session, _target(reminder))
    return _request(record, reminder, obligation)


async def _lifecycle(
    session: AsyncSession, record: RecipientOccurrenceRecord, event: str
) -> None:
    await append_outbox(
        session,
        aggregate_type="recipient-occurrence",
        aggregate_id=record.occurrence_id,
        event_type=f"recipient_occurrence.{event}/v1",
        payload={"occurrence_id": record.occurrence_id, "version": int(record.version)},
        version=int(record.version),
    )
