from __future__ import annotations

import datetime

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from apps.reminder.app import occurrence as fsm
from apps.reminder.app.database.models import (
    OutboxRecord,
    RecipientObligation,
    RecipientOccurrenceRecord,
    Reminder,
)
from apps.reminder.app.dependencies import FakeEvidenceStore
from apps.reminder.app.occurrence_service import (
    advance_occurrence,
    cancel_occurrence,
    create_scheduled_occurrence,
    cross_effect_boundary,
    reschedule_occurrence,
)
from contracts.v1.occurrence import (
    MaterializationProvenance,
    MaterializedFire,
    OccurrenceTransitionError,
)
from contracts.v1.plan import ScheduleIntent

NOW = datetime.datetime(2026, 9, 8, 3, 30, tzinfo=datetime.UTC)


def _materialized(day: int = 8) -> MaterializedFire:
    return MaterializedFire(
        fire_at_utc=NOW + datetime.timedelta(days=day - 8),
        provenance=MaterializationProvenance(
            rule_version="r/v1",
            source_resource_version=7,
            observed_anchor=f"2026-09-{day + 7:02d}",
            tz_database_version="2026a",
        ),
    )


async def _seed(
    sessions: async_sessionmaker[AsyncSession],
) -> tuple[str, str]:
    schedule = ScheduleIntent(
        anchor_field="dueDate",
        anchor_value="2026-09-15",
        offset_days=7,
        direction="before",
        fire_local_time="09:00",
        timezone="Asia/Kolkata",
    )
    async with sessions() as session:
        reminder = Reminder(
            policy_id="tender-due-date",
            policy_version=1,
            reminder_key="tender:t-1:due",
            event_type="due",
            subject_installation_id="erp",
            subject_resource_type="erp.tender/v1",
            subject_resource_id="t-1",
            schedule_payload=schedule.model_dump(mode="json"),
            desired_digest="sha256:desired",
        )
        session.add(reminder)
        await session.flush()
        obligation = RecipientObligation(
            reminder_id=reminder.id,
            person_installation_id="contact",
            person_resource_id="person-1",
        )
        session.add(obligation)
        await session.commit()
        return reminder.id, obligation.id


async def _create(
    session: AsyncSession,
    reminder_id: str,
    obligation_id: str,
    store: FakeEvidenceStore,
) -> RecipientOccurrenceRecord:
    return await create_scheduled_occurrence(
        session,
        reminder_id=reminder_id,
        obligation_id=obligation_id,
        materialized=_materialized(),
        policy_digest="sha256:policy",
        evidence_digest="sha256:evidence",
        evidence_store=store,
    )


async def test_create_replay_is_a_complete_no_op(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    reminder_id, obligation_id = await _seed(sessions)
    store = FakeEvidenceStore()
    async with sessions() as session:
        first = await _create(session, reminder_id, obligation_id, store)
        await session.commit()
        occurrence_id = first.occurrence_id
    async with sessions() as session:
        replay = await _create(session, reminder_id, obligation_id, store)
        await session.commit()
        assert replay.occurrence_id == occurrence_id
    async with sessions() as session:
        assert len((await session.execute(select(RecipientOccurrenceRecord))).scalars().all()) == 1
        assert len((await session.execute(select(OutboxRecord))).scalars().all()) == 1


async def test_occurrence_and_lifecycle_event_roll_back_together(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    reminder_id, obligation_id = await _seed(sessions)
    async with sessions() as session:
        await _create(session, reminder_id, obligation_id, FakeEvidenceStore())
        await session.rollback()
    async with sessions() as session:
        occurrence = (
            await session.execute(select(RecipientOccurrenceRecord))
        ).scalar_one_or_none()
        assert occurrence is None
        assert (await session.execute(select(OutboxRecord))).scalar_one_or_none() is None


async def test_pre_boundary_reschedule_and_cancel(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    reminder_id, obligation_id = await _seed(sessions)
    store = FakeEvidenceStore()
    async with sessions() as session:
        record = await _create(session, reminder_id, obligation_id, store)
        occurrence_id = record.occurrence_id
        await reschedule_occurrence(
            session,
            occurrence_id,
            _materialized(9),
            evidence_digest="sha256:evidence-2",
            evidence_store=store,
        )
        await cancel_occurrence(session, occurrence_id, terminal_at=NOW)
        await session.commit()
    async with sessions() as session:
        record = (await session.execute(select(RecipientOccurrenceRecord))).scalar_one()
        assert record.state == "cancelled"
        assert record.terminal_at is not None
        events = (await session.execute(select(OutboxRecord))).scalars().all()
        assert [event.event_type for event in events] == [
            "recipient_occurrence.scheduled/v1",
            "recipient_occurrence.rescheduled/v1",
            "recipient_occurrence.cancelled/v1",
        ]


async def test_post_boundary_reschedule_and_cancel_fail_closed(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    reminder_id, obligation_id = await _seed(sessions)
    store = FakeEvidenceStore()
    async with sessions() as session:
        record = await _create(session, reminder_id, obligation_id, store)
        occurrence_id = record.occurrence_id
        await advance_occurrence(session, occurrence_id, fsm.begin_revalidation, "revalidating")
        await advance_occurrence(session, occurrence_id, fsm.mark_ready, "ready")
        await cross_effect_boundary(
            session,
            occurrence_id,
            intent_digest="sha256:intent",
            invocation_id="delivery-1",
            boundary_at=NOW,
        )
        with pytest.raises(OccurrenceTransitionError):
            await reschedule_occurrence(
                session,
                occurrence_id,
                _materialized(9),
                evidence_digest="sha256:new",
                evidence_store=store,
            )
        with pytest.raises(OccurrenceTransitionError):
            await cancel_occurrence(session, occurrence_id, terminal_at=NOW)
        await session.rollback()
