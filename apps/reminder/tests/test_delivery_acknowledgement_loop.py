from __future__ import annotations

import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from apps.reminder.app import acknowledgement
from apps.reminder.app.channel_event_intake import ChannelEventIntake
from apps.reminder.app.database.models import (
    OutboxRecord,
    RecipientObligation,
    RecipientOccurrenceRecord,
    Reminder,
    WorkOutboxRecord,
)
from apps.reminder.app.dependencies import FakeEvidenceStore
from contracts.v1.acknowledgement import (
    AcknowledgementIdentityProof,
    ExplicitAcknowledgementAction,
)
from contracts.v1.channel import ChannelMessageEvent
from contracts.v1.dependencies import EventDelivery, EventEnvelope
from contracts.v1.identifiers import PersonReference, ResourceReference

NOW = datetime.datetime(2026, 7, 18, 12, 0, tzinfo=datetime.UTC)


async def _seed(sessions: async_sessionmaker[AsyncSession]) -> tuple[str, str]:
    async with sessions() as session:
        reminder = Reminder(
            policy_id="p",
            policy_version=1,
            reminder_key="tender:t-1:due",
            event_type="due",
            subject_installation_id="erp",
            subject_resource_type="erp.tender/v1",
            subject_resource_id="t-1",
            schedule_payload={},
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
        await session.flush()
        occurrence = RecipientOccurrenceRecord(
            occurrence_id="occ-1",
            reminder_id=reminder.id,
            obligation_id=obligation.id,
            schedule_payload={},
            materialization_payload={
                "rule_version": "r/v1",
                "source_resource_version": 1,
                "observed_anchor": "2026-07-18",
                "tz_database_version": "2026a",
            },
            fire_at_utc=NOW,
            policy_digest="sha256:policy",
            evidence_digest="sha256:evidence",
            state="provider_accepted",
            version=7,
        )
        session.add(occurrence)
        nonce = await acknowledgement.issue_nonce(
            session,
            occurrence_id=occurrence.occurrence_id,
            obligation_id=obligation.id,
            permitted_person_resource_id="person-1",
            action_digest="sha256:action",
            issued_at=NOW,
            expires_at=NOW + datetime.timedelta(hours=1),
        )
        await session.commit()
        return obligation.id, nonce.nonce


def _delivery(event_id: str) -> EventDelivery:
    return EventDelivery(
        delivery_id=f"delivery:{event_id}",
        delivery_attempt=1,
        envelope=EventEnvelope(
            event_id=event_id,
            event_type="whatsapp.message.delivered/v1",
            aggregate=ResourceReference(
                installation_id="reminder",
                resource_type="reminder.recipient-occurrence/v1",
                resource_id="occ-1",
            ),
            aggregate_version=1,
            occurred_at=NOW,
            published_at=NOW,
            payload_evidence_digest="sha256:channel-event",
        ),
    )


async def test_channel_events_are_deduplicated_and_forward_only(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(sessions)
    intake = ChannelEventIntake(sessions, FakeEvidenceStore())
    event = ChannelMessageEvent(
        occurrence_id="occ-1", kind="delivered", observed_at=NOW
    )

    assert await intake.consume(_delivery("evt-1"), event, logical_time=NOW) == "applied"
    assert await intake.consume(_delivery("evt-1"), event, logical_time=NOW) == "duplicate"

    async with sessions() as session:
        occurrence = (await session.execute(select(RecipientOccurrenceRecord))).scalar_one()
        work = (await session.execute(select(WorkOutboxRecord))).scalars().all()
        assert occurrence.state == "delivered"
        assert len(work) == 1 and work[0].command_id == "channel:evt-1"


async def test_acknowledgement_atomically_converges_owned_state_and_stages_signal(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    obligation_id, nonce = await _seed(sessions)
    store = FakeEvidenceStore()
    action = ExplicitAcknowledgementAction(
        occurrence_id="occ-1",
        nonce=nonce,
        action_digest="sha256:action",
        expires_at=NOW + datetime.timedelta(hours=1),
    )
    proof = AcknowledgementIdentityProof(
        person=PersonReference(installation_id="contact", resource_id="person-1"),
        proof_digest="sha256:proof",
    )
    async with sessions() as session:
        result = await acknowledgement.acknowledge(
            session, action, proof, now=NOW, evidence_store=store
        )
        await session.commit()

    assert result.status == "acknowledged"
    async with sessions() as session:
        occurrence = (await session.execute(select(RecipientOccurrenceRecord))).scalar_one()
        obligation = await session.get(RecipientObligation, obligation_id)
        work = (await session.execute(select(WorkOutboxRecord))).scalar_one()
        events = (await session.execute(select(OutboxRecord))).scalars().all()
        assert occurrence.state == "satisfied" and occurrence.terminal_at is not None
        assert obligation is not None and obligation.status == "satisfied"
        assert work.status == "pending" and work.command_type == "signal"
        assert {event.event_type for event in events} == {
            "recipient_occurrence.satisfied/v1",
            "business_acknowledgement.recorded/v1",
        }


async def test_action_expiry_and_person_installation_are_exactly_bound(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    _obligation_id, nonce = await _seed(sessions)
    proof = AcknowledgementIdentityProof(
        person=PersonReference(installation_id="other-contact", resource_id="person-1"),
        proof_digest="sha256:proof",
    )
    mismatched = ExplicitAcknowledgementAction(
        occurrence_id="occ-1",
        nonce=nonce,
        action_digest="sha256:action",
        expires_at=NOW + datetime.timedelta(minutes=30),
    )
    async with sessions() as session:
        result = await acknowledgement.acknowledge(session, mismatched, proof, now=NOW)
    assert result.status == "rejected_action_mismatch"
