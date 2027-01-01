from __future__ import annotations

import datetime

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from apps.reminder.app.database.models import (
    AcknowledgementNonce,
    BusinessAcknowledgement,
    GovernanceState,
    OutboxRecord,
    OwnerPurgeReceiptRecord,
    RecipientObligation,
    RecipientOccurrenceRecord,
    Reminder,
    WorkOutboxRecord,
)
from apps.reminder.app.governance import (
    GovernanceAccessDenied,
    HmacReceiptSigner,
    apply_governance_command,
    assert_access_allowed,
    reconcile_purge,
)
from contracts.v1.governance import GovernanceCommand, GovernanceCommandType
from contracts.v1.identifiers import ResourceReference

NOW = datetime.datetime(2026, 7, 17, 12, 0, tzinfo=datetime.UTC)
TARGET = ResourceReference(
    installation_id="erp", resource_type="erp.tender/v1", resource_id="t-1"
)


def _command(
    command_id: str, sequence: int, kind: GovernanceCommandType
) -> GovernanceCommand:
    return GovernanceCommand(
        command_id=command_id,
        sequence=sequence,
        target=TARGET,
        command_type=kind,
        issued_at=NOW,
    )


async def _apply(
    sessions: async_sessionmaker[AsyncSession], command: GovernanceCommand
):
    async with sessions() as session:
        outcome = await apply_governance_command(session, command)
        await session.commit()
        return outcome


async def _seed_copy(sessions: async_sessionmaker[AsyncSession]) -> None:
    async with sessions() as session:
        reminder = Reminder(
            policy_id="p-1",
            policy_version=1,
            reminder_key="tender:t-1:due",
            event_type="due",
            subject_installation_id=TARGET.installation_id,
            subject_resource_type=TARGET.resource_type,
            subject_resource_id=TARGET.resource_id,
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
            occurrence_id="occurrence-1",
            reminder_id=reminder.id,
            obligation_id=obligation.id,
            schedule_payload={},
            materialization_payload={},
            fire_at_utc=NOW,
            policy_digest="sha256:policy",
            evidence_digest="sha256:evidence",
            state="scheduled",
            version=2,
        )
        session.add_all(
            [
                occurrence,
                WorkOutboxRecord(
                    occurrence_id=occurrence.occurrence_id,
                    command_type="start",
                    payload_digest="sha256:work",
                ),
                AcknowledgementNonce(
                    occurrence_id=occurrence.occurrence_id,
                    obligation_id=obligation.id,
                    nonce="nonce-1",
                    permitted_person_resource_id="person-1",
                    action_digest="sha256:action",
                    issued_at=NOW,
                    expires_at=NOW + datetime.timedelta(hours=1),
                ),
                BusinessAcknowledgement(
                    occurrence_id=occurrence.occurrence_id,
                    obligation_id=obligation.id,
                    person_resource_id="person-1",
                    action_digest="sha256:action",
                    nonce="business-nonce-1",
                    acknowledged_at=NOW,
                ),
            ]
        )
        await session.commit()


async def test_withdrawal_fences_access_before_ack_and_is_idempotent(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    command = _command("withdraw-1", 1, GovernanceCommandType.withdraw_access)
    first = await _apply(sessions, command)
    second = await _apply(sessions, command)

    assert first.status == "accepted"
    assert second == first
    async with sessions() as session:
        with pytest.raises(GovernanceAccessDenied):
            await assert_access_allowed(session, TARGET)
        state = (await session.execute(select(GovernanceState))).scalar_one()
        events = (await session.execute(select(OutboxRecord))).scalars().all()
        assert state.access_withdrawn is True
        assert state.last_sequence == 1
        assert len(events) == 1


async def test_stale_gapped_and_contradictory_commands_are_rejected(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await _apply(sessions, _command("withdraw-1", 1, GovernanceCommandType.withdraw_access))

    stale = await _apply(
        sessions, _command("stale", 1, GovernanceCommandType.inventory_owned_copies)
    )
    gapped = await _apply(sessions, _command("gap", 3, GovernanceCommandType.apply_hold))
    contradictory = await _apply(
        sessions, _command("withdraw-2", 2, GovernanceCommandType.withdraw_access)
    )

    assert stale.reason == "stale_sequence"
    assert gapped.reason == "gapped_sequence"
    assert contradictory.reason == "access_already_withdrawn"
    async with sessions() as session:
        state = (await session.execute(select(GovernanceState))).scalar_one()
        assert state.last_sequence == 1


async def test_hold_blocks_purge_until_released(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await _apply(sessions, _command("withdraw", 1, GovernanceCommandType.withdraw_access))
    await _apply(sessions, _command("hold", 2, GovernanceCommandType.apply_hold))
    blocked = await _apply(
        sessions, _command("purge-blocked", 3, GovernanceCommandType.purge_owned_copies)
    )
    released = await _apply(
        sessions, _command("release", 3, GovernanceCommandType.release_hold)
    )
    pending = await _apply(
        sessions, _command("purge", 4, GovernanceCommandType.purge_owned_copies)
    )

    assert blocked.reason == "hold_active"
    assert released.status == "accepted"
    assert pending.status == "accepted"


async def test_inventory_and_purge_return_verified_receipt(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_copy(sessions)
    await _apply(sessions, _command("withdraw", 1, GovernanceCommandType.withdraw_access))
    inventory = await _apply(
        sessions, _command("inventory", 2, GovernanceCommandType.inventory_owned_copies)
    )
    await _apply(sessions, _command("purge", 3, GovernanceCommandType.purge_owned_copies))
    signer = HmacReceiptSigner(key=b"test-secret", key_id="test-key")

    async with sessions() as session:
        signed = await reconcile_purge(session, TARGET, signer=signer, now=NOW)
        await session.commit()

    assert inventory.inventory is not None
    assert inventory.inventory.reminder_count == 1
    assert inventory.inventory.obligation_count == 1
    assert signed is not None and signer.verify(signed)
    assert signed.receipt.inventory_digest == inventory.inventory.inventory_digest
    async with sessions() as session:
        assert (await session.execute(select(Reminder))).scalar_one_or_none() is None
        assert (await session.execute(select(RecipientObligation))).scalar_one_or_none() is None
        assert (
            await session.execute(select(RecipientOccurrenceRecord))
        ).scalar_one_or_none() is None
        assert (await session.execute(select(WorkOutboxRecord))).scalar_one_or_none() is None
        assert (await session.execute(select(AcknowledgementNonce))).scalar_one_or_none() is None
        assert (
            await session.execute(select(BusinessAcknowledgement))
        ).scalar_one_or_none() is None
        receipt = (await session.execute(select(OwnerPurgeReceiptRecord))).scalar_one()
        state = (await session.execute(select(GovernanceState))).scalar_one()
        assert receipt.receipt_digest.startswith("sha256:")
        assert state.purge_status == "completed"


class _InvalidVerifier(HmacReceiptSigner):
    def verify(self, signed):
        return False


async def test_indeterminate_receipt_can_be_reconciled(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_copy(sessions)
    await _apply(sessions, _command("withdraw", 1, GovernanceCommandType.withdraw_access))
    await _apply(sessions, _command("purge", 2, GovernanceCommandType.purge_owned_copies))

    async with sessions() as session:
        result = await reconcile_purge(
            session,
            TARGET,
            signer=_InvalidVerifier(key=b"bad", key_id="bad-key"),
            now=NOW,
        )
        await session.commit()
    assert result is None

    signer = HmacReceiptSigner(key=b"good", key_id="good-key")
    async with sessions() as session:
        result = await reconcile_purge(session, TARGET, signer=signer, now=NOW)
        await session.commit()
    assert result is not None and signer.verify(result)


async def test_governance_state_and_audit_roll_back_together(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    async with sessions() as session:
        await apply_governance_command(
            session, _command("withdraw", 1, GovernanceCommandType.withdraw_access)
        )
        await session.rollback()

    async with sessions() as session:
        assert (await session.execute(select(GovernanceState))).scalar_one_or_none() is None
        assert (await session.execute(select(OutboxRecord))).scalar_one_or_none() is None
