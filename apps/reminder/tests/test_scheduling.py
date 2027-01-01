from __future__ import annotations

import datetime

import pytest

from apps.reminder.app.occurrence import cancel_occurrence
from apps.reminder.app.scheduling import (
    PlanDigestMismatch,
    PlanEvidenceMismatch,
    list_occurrences,
    reconcile_plan,
)
from apps.reminder.tests.scenarios import (
    BOTH,
    JAVED,
    apply_plan,
    evidence_for,
    tender,
    tender_release,
)
from contracts.v1.occurrence import RecipientOccurrenceState
from contracts.v1.plan import ScheduleIntent

# 7 days before 2026-09-15 at 09:00 Asia/Kolkata (UTC+5:30, no DST) = 2026-09-08 03:30Z.
EXPECTED_FIRE = datetime.datetime(2026, 9, 8, 3, 30, tzinfo=datetime.UTC)


def _utc(value: datetime.datetime | None) -> datetime.datetime:
    """sqlite returns naive datetimes; the materializer returns aware ones."""
    assert value is not None, "a scheduled occurrence always has a fire instant"
    return value if value.tzinfo else value.replace(tzinfo=datetime.UTC)


def _provenance(occurrence) -> dict:
    assert occurrence.materialization is not None
    return occurrence.materialization


def _scheduled(occurrences, reminder_key: str):
    return [o for o in occurrences if o.reminder_key == reminder_key]


async def test_one_occurrence_is_scheduled_per_active_recipient(sessions) -> None:
    release = tender_release()
    async with sessions() as session:
        applied = await apply_plan(session, release, [tender("tender_A")])
        await session.commit()
        stored = await list_occurrences(session, "tender:tender_A:due_date")

    assert {o.person_resource_id for o in stored} == {"person_javed", "person_meera"}
    assert all(o.state == RecipientOccurrenceState.scheduled for o in stored)
    assert {_utc(o.fire_at_utc) for o in stored} == {EXPECTED_FIRE}
    assert applied.outcomes.created == 1


async def test_occurrence_carries_materialization_provenance(sessions) -> None:
    release = tender_release()
    async with sessions() as session:
        await apply_plan(session, release, [tender("tender_A", source_version=7)])
        await session.commit()
        occurrence = (await list_occurrences(session, "tender:tender_A:due_date"))[0]

    assert _provenance(occurrence)["source_resource_version"] == 7
    assert _provenance(occurrence)["calendar_adjustment"] == "none"
    assert _provenance(occurrence)["dst_decision"] == "none"
    assert occurrence.schedule_payload["anchor_value"] == "2026-09-15"
    assert occurrence.schedule_version == 1


async def test_audience_removal_cancels_only_the_recipient_that_left(sessions) -> None:
    release = tender_release()
    async with sessions() as session:
        await apply_plan(session, release, [tender("tender_A", audience=BOTH)])
        await session.commit()
        await apply_plan(session, release, [tender("tender_A", audience=(JAVED,))])
        await session.commit()
        occurrences = await list_occurrences(session, "tender:tender_A:due_date")
        by_person = {o.person_resource_id: o for o in occurrences}

    assert by_person["person_javed"].state == RecipientOccurrenceState.scheduled
    assert by_person["person_meera"].state == RecipientOccurrenceState.cancelled


async def test_audience_addition_schedules_a_new_recipient_without_touching_siblings(
    sessions,
) -> None:
    release = tender_release()
    async with sessions() as session:
        await apply_plan(session, release, [tender("tender_A", audience=(JAVED,))])
        await session.commit()
        original = (await list_occurrences(session, "tender:tender_A:due_date"))[0].id
        await apply_plan(session, release, [tender("tender_A", audience=BOTH)])
        await session.commit()
        occurrences = await list_occurrences(session, "tender:tender_A:due_date")
        by_person = {o.person_resource_id: o for o in occurrences}

    assert by_person["person_javed"].id == original
    assert by_person["person_javed"].schedule_version == 1
    assert by_person["person_meera"].state == RecipientOccurrenceState.scheduled


async def test_moved_due_date_reschedules_every_recipient(sessions) -> None:
    release = tender_release()
    async with sessions() as session:
        await apply_plan(session, release, [tender("tender_A")])
        await session.commit()
        await apply_plan(session, release, [tender("tender_A", due="2026-10-15")])
        await session.commit()
        stored = await list_occurrences(session, "tender:tender_A:due_date")

    assert {_utc(o.fire_at_utc) for o in stored} == {
        datetime.datetime(2026, 10, 8, 3, 30, tzinfo=datetime.UTC)
    }
    assert {o.schedule_version for o in stored} == {2}
    assert all(o.state == RecipientOccurrenceState.scheduled for o in stored)


async def test_suppressing_the_subject_cancels_its_occurrences(sessions) -> None:
    release = tender_release()
    async with sessions() as session:
        await apply_plan(session, release, [tender("tender_A")])
        await session.commit()
        await apply_plan(session, release, [tender("tender_A", status="AWARDED")])
        await session.commit()
        stored = await list_occurrences(session, "tender:tender_A:due_date")

    assert stored and all(o.state == RecipientOccurrenceState.cancelled for o in stored)


async def test_occurrences_are_never_duplicated_by_a_replayed_plan(sessions) -> None:
    release = tender_release()
    async with sessions() as session:
        applied = await apply_plan(session, release, [tender("tender_A")])
        await session.commit()
        for _ in range(3):
            await apply_plan(session, release, [tender("tender_A")])
            await session.commit()
        stored = await list_occurrences(session, "tender:tender_A:due_date")

    assert len(stored) == len(applied.occurrences) == 2


async def test_an_occurrence_past_its_boundary_cannot_be_cancelled_by_a_replan(
    sessions,
) -> None:
    release = tender_release()
    async with sessions() as session:
        await apply_plan(session, release, [tender("tender_A")])
        await session.commit()
        stored = await list_occurrences(session, "tender:tender_A:due_date")
        for occurrence in stored:
            occurrence.state = RecipientOccurrenceState.effect_releasing
        await session.commit()

        await apply_plan(session, release, [tender("tender_A", due="2026-12-01")])
        await session.commit()
        occurrences = await list_occurrences(session, "tender:tender_A:due_date")
        after = {o.person_resource_id: o for o in occurrences}

    assert {o.state for o in after.values()} == {RecipientOccurrenceState.effect_releasing}


async def test_scheduling_rejects_a_plan_built_from_different_evidence(sessions) -> None:
    release = tender_release()
    async with sessions() as session:
        applied = await apply_plan(session, release, [tender("tender_A")])
        await session.commit()
        other_evidence = evidence_for(release, [tender("tender_A", source_version=8)])
        with pytest.raises(PlanEvidenceMismatch):
            await reconcile_plan(session, applied.evaluation.plan, other_evidence)


async def test_scheduling_rejects_a_plan_whose_digest_was_tampered(sessions) -> None:
    release = tender_release()
    async with sessions() as session:
        applied = await apply_plan(session, release, [tender("tender_A")])
        await session.commit()
        plan = applied.evaluation.plan.model_copy(deep=True)
        plan.desired[0].schedule = ScheduleIntent(
            anchor_field="dueDate", anchor_value="2026-09-15", offset_days=0,
            direction="before", fire_local_time="09:00", timezone="Asia/Kolkata",
        )
        with pytest.raises(PlanDigestMismatch):
            await reconcile_plan(session, plan, applied.evidence)


async def test_cancelling_an_occurrence_directly_emits_a_cancelled_event(sessions) -> None:
    release = tender_release()
    async with sessions() as session:
        await apply_plan(session, release, [tender("tender_A")])
        await session.commit()
        occurrence = (await list_occurrences(session, "tender:tender_A:due_date"))[0]
        await cancel_occurrence(session, occurrence)
        await session.commit()
        from sqlalchemy import select

        from apps.reminder.app.database.models import OutboxRecord

        events = [
            r.event_type
            for r in (await session.execute(select(OutboxRecord))).scalars()
            if r.aggregate_id == occurrence.id
        ]

    assert occurrence.state == RecipientOccurrenceState.cancelled
    assert events == [
        "reminder.recipient-occurrence.planned/v1",
        "reminder.recipient-occurrence.cancelled/v1",
    ]


async def test_replanning_without_change_leaves_occurrences_untouched(sessions) -> None:
    release = tender_release()
    async with sessions() as session:
        await apply_plan(session, release, [tender("tender_A")])
        await session.commit()
        occurrences = await list_occurrences(session, "tender:tender_A:due_date")
        before = {o.id: (o.state, o.schedule_version, o.fire_at_utc) for o in occurrences}
        outcome = await apply_plan(session, release, [tender("tender_A")])
        await session.commit()
        occurrences = await list_occurrences(session, "tender:tender_A:due_date")
        after = {o.id: (o.state, o.schedule_version, o.fire_at_utc) for o in occurrences}

    assert outcome.outcomes.unchanged == 1
    assert after == before
