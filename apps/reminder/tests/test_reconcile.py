from __future__ import annotations

import datetime

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from apps.reminder.app.database.models import OutboxRecord, RecipientObligation, Reminder
from apps.reminder.app.evaluator import EVALUATOR_RELEASE, evaluate
from apps.reminder.app.reconcile import reconcile
from contracts.v1.evidence import EvaluationEvidenceBundle, SubjectProjection
from contracts.v1.identifiers import PersonReference
from contracts.v1.policy import ReminderPolicy, SuppressionCondition

_OBSERVED = datetime.datetime(2026, 7, 16, 8, 0, tzinfo=datetime.UTC)
_ASSEMBLED = datetime.datetime(2026, 7, 16, 9, 0, tzinfo=datetime.UTC)

POLICY = ReminderPolicy(
    policy_id="tender-due-date",
    version=1,
    subject_resource_type="erp.tender/v1",
    event_type="due_date",
    reminder_key_namespace="tender",
    anchor_field="dueDate",
    offset_days=7,
    direction="before",
    suppressions=[
        SuppressionCondition(field="status", operator="in", values=["AWARDED", "CANCELLED"]),
    ],
)


def _subject(rid: str, status: str, due: str, persons: list[str]) -> SubjectProjection:
    return SubjectProjection(
        installation_id="erp",
        resource_type="erp.tender/v1",
        resource_id=rid,
        source_version=7,
        observed_at=_OBSERVED,
        fields={"dueDate": due, "status": status},
        audience_refs=[PersonReference(installation_id="contact", resource_id=p) for p in persons],
    )


def _bundle(subjects: list[SubjectProjection]) -> EvaluationEvidenceBundle:
    return EvaluationEvidenceBundle(
        policy_id=POLICY.policy_id,
        policy_version=POLICY.version,
        evaluator_release=EVALUATOR_RELEASE,
        assembled_at=_ASSEMBLED,
        subjects=subjects,
        provenance_digest="sha256:upstream-0",
    )


def _plan(subjects: list[SubjectProjection]):
    return evaluate(POLICY, _bundle(subjects)).plan


async def test_reconcile_creates_reminder_with_one_obligation_per_recipient(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    plan = _plan([_subject("t_1", "ACTIVE", "2026-09-15", ["javed", "ravi"])])
    async with sessions() as session:
        outcome = await reconcile(session, plan)
        await session.commit()

    assert outcome.created == 1
    async with sessions() as session:
        reminder = (await session.execute(select(Reminder))).scalar_one()
        assert reminder.status == "active"
        assert reminder.reminder_key == "tender:t_1:due_date"
        obligations = (await session.execute(select(RecipientObligation))).scalars().all()
        assert {o.person_resource_id for o in obligations} == {"javed", "ravi"}
        assert all(o.status == "active" for o in obligations)


async def test_reconcile_is_idempotent_on_repeated_plan(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    plan = _plan([_subject("t_1", "ACTIVE", "2026-09-15", ["javed"])])

    async with sessions() as session:
        first = await reconcile(session, plan)
        await session.commit()
    async with sessions() as session:
        second = await reconcile(session, plan)
        await session.commit()

    assert first.created == 1
    assert second.unchanged == 1 and second.created == 0

    async with sessions() as session:
        reminders = (await session.execute(select(Reminder))).scalars().all()
        assert len(reminders) == 1
        events = (await session.execute(select(OutboxRecord))).scalars().all()
        assert len(events) == 1  # only the initial planned event, no duplicate on re-run


async def test_reconcile_cancels_when_subject_no_longer_desired(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    async with sessions() as session:
        await reconcile(session, _plan([_subject("t_1", "ACTIVE", "2026-09-15", ["javed"])]))
        await session.commit()
    async with sessions() as session:
        outcome = await reconcile(session, _plan([]))  # nothing desired anymore
        await session.commit()

    assert outcome.cancelled == 1
    async with sessions() as session:
        reminder = (await session.execute(select(Reminder))).scalar_one()
        assert reminder.status == "cancelled"
        obligation = (await session.execute(select(RecipientObligation))).scalar_one()
        assert obligation.status == "cancelled"


async def test_reconcile_updates_audience_without_overwriting_siblings(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    async with sessions() as session:
        await reconcile(session, _plan([_subject("t_1", "ACTIVE", "2026-09-15", ["javed"])]))
        await session.commit()

    # Audience grows: javed stays, meena is added. Neither overwrites the other.
    async with sessions() as session:
        outcome = await reconcile(
            session, _plan([_subject("t_1", "ACTIVE", "2026-09-15", ["javed", "meena"])])
        )
        await session.commit()

    assert outcome.updated == 1
    async with sessions() as session:
        obligations = (await session.execute(select(RecipientObligation))).scalars().all()
        active = {o.person_resource_id for o in obligations if o.status == "active"}
        assert active == {"javed", "meena"}


async def test_reconcile_commits_state_and_events_atomically(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    with pytest.raises(RuntimeError, match="boom"):
        async with sessions() as session:
            await reconcile(session, _plan([_subject("t_1", "ACTIVE", "2026-09-15", ["javed"])]))
            raise RuntimeError("boom")

    async with sessions() as session:
        assert (await session.execute(select(Reminder))).scalar_one_or_none() is None
        assert (await session.execute(select(OutboxRecord))).scalar_one_or_none() is None
