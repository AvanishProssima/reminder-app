from __future__ import annotations

import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from apps.reminder.app import acknowledgement
from apps.reminder.app.database.models import BusinessAcknowledgement, RecipientObligation, Reminder
from contracts.v1.acknowledgement import (
    AcknowledgementIdentityProof,
    AcknowledgementProposal,
    ExplicitAcknowledgementAction,
)
from contracts.v1.identifiers import PersonReference

NOW = datetime.datetime(2026, 7, 16, 12, 0, tzinfo=datetime.UTC)
EXPIRY = datetime.datetime(2026, 7, 16, 13, 0, tzinfo=datetime.UTC)


async def _seed(
    sessions: async_sessionmaker[AsyncSession],
    *,
    permitted: str = "person_javed",
    delegate_authorized: bool = False,
) -> tuple[str, str]:
    async with sessions() as session:
        reminder = Reminder(
            policy_id="p",
            policy_version=1,
            reminder_key="tender:t_1:due_date",
            event_type="due_date",
            subject_installation_id="erp",
            subject_resource_type="erp.tender/v1",
            subject_resource_id="t_1",
            schedule_payload={},
            desired_digest="d",
            status="active",
            version=1,
        )
        session.add(reminder)
        await session.flush()
        obligation = RecipientObligation(
            reminder_id=reminder.id,
            person_installation_id="contact",
            person_resource_id=permitted,
            status="active",
            version=1,
        )
        session.add(obligation)
        await session.flush()
        nonce = await acknowledgement.issue_nonce(
            session,
            occurrence_id="ro_1",
            obligation_id=obligation.id,
            permitted_person_resource_id=permitted,
            action_digest="digest-1",
            issued_at=NOW,
            expires_at=EXPIRY,
            delegate_authorized=delegate_authorized,
        )
        await session.commit()
        return obligation.id, nonce.nonce


def _action(nonce: str) -> ExplicitAcknowledgementAction:
    return ExplicitAcknowledgementAction(
        occurrence_id="ro_1", nonce=nonce, action_digest="digest-1", expires_at=EXPIRY
    )


def _proof(person_id: str, *, is_delegate: bool = False) -> AcknowledgementIdentityProof:
    return AcknowledgementIdentityProof(
        person=PersonReference(installation_id="contact", resource_id=person_id),
        is_delegate=is_delegate,
        proof_digest="sha256:contact-proof",
    )


async def _ack(
    sessions: async_sessionmaker[AsyncSession],
    nonce: str,
    proof: AcknowledgementIdentityProof,
    *,
    now: datetime.datetime = NOW,
):
    async with sessions() as session:
        result = await acknowledgement.acknowledge(session, _action(nonce), proof, now=now)
        await session.commit()
    return result


async def test_valid_acknowledgement_consumes_nonce_and_satisfies(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    obligation_id, nonce = await _seed(sessions)
    result = await _ack(sessions, nonce, _proof("person_javed"))

    assert result.status == "acknowledged" and result.satisfied
    async with sessions() as session:
        obligation = await session.get(RecipientObligation, obligation_id)
        assert obligation is not None and obligation.status == "satisfied"
        ack = (await session.execute(select(BusinessAcknowledgement))).scalar_one()
        assert ack.nonce == nonce


async def test_duplicate_nonce_is_rejected(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    _obligation_id, nonce = await _seed(sessions)
    first = await _ack(sessions, nonce, _proof("person_javed"))
    second = await _ack(sessions, nonce, _proof("person_javed"))

    assert first.status == "acknowledged"
    assert second.status == "rejected_already_used"


async def test_expired_nonce_is_rejected(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    _obligation_id, nonce = await _seed(sessions)
    late = datetime.datetime(2026, 7, 16, 14, 0, tzinfo=datetime.UTC)
    result = await _ack(sessions, nonce, _proof("person_javed"), now=late)

    assert result.status == "rejected_expired" and not result.satisfied


async def test_wrong_sender_is_rejected(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    _obligation_id, nonce = await _seed(sessions)
    result = await _ack(sessions, nonce, _proof("someone_else"))

    assert result.status == "rejected_wrong_sender"


async def test_authorized_delegate_can_acknowledge(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    _obligation_id, nonce = await _seed(sessions, delegate_authorized=True)
    result = await _ack(sessions, nonce, _proof("manager_x", is_delegate=True))

    assert result.status == "acknowledged"


async def test_unauthorized_delegate_is_rejected(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    _obligation_id, nonce = await _seed(sessions, delegate_authorized=False)
    result = await _ack(sessions, nonce, _proof("manager_x", is_delegate=True))

    assert result.status == "rejected_wrong_sender"


def test_free_text_proposal_is_not_an_explicit_action() -> None:
    # ADR 0095: free text is non-authoritative and has no path to satisfy in this release.
    proposal = AcknowledgementProposal(occurrence_id="ro_1", text_digest="sha256:hi")
    assert not isinstance(proposal, ExplicitAcknowledgementAction)
