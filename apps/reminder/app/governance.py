"""Owner-local governance fence, command ordering, and purge reconciliation."""

from __future__ import annotations

import base64
import datetime
import hashlib
import hmac
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.reminder.app.audit import append_outbox
from apps.reminder.app.database.models import (
    AcknowledgementNonce,
    BusinessAcknowledgement,
    GovernanceCommandRecord,
    GovernanceState,
    OwnerPurgeReceiptRecord,
    RecipientObligation,
    RecipientOccurrenceRecord,
    Reminder,
    WorkOutboxRecord,
)
from contracts.v1.canonical import canonical_bytes, digest
from contracts.v1.governance import (
    GovernanceCommand,
    GovernanceCommandOutcome,
    GovernanceCommandType,
    OwnedCopyInventory,
    OwnerPurgeReceipt,
    SignedOwnerPurgeReceipt,
)
from contracts.v1.identifiers import ResourceReference


class GovernanceAccessDenied(PermissionError):
    pass


@dataclass(frozen=True)
class HmacReceiptSigner:
    """Deployment-local signer seam; production supplies a rotated secret and key id."""

    key: bytes
    key_id: str

    def sign(self, receipt: OwnerPurgeReceipt) -> SignedOwnerPurgeReceipt:
        payload = canonical_bytes(receipt.model_dump(mode="json"))
        signature = base64.urlsafe_b64encode(hmac.new(self.key, payload, hashlib.sha256).digest())
        return SignedOwnerPurgeReceipt(
            receipt=receipt,
            key_id=self.key_id,
            signature=signature.rstrip(b"=").decode("ascii"),
        )

    def verify(self, signed: SignedOwnerPurgeReceipt) -> bool:
        if signed.key_id != self.key_id:
            return False
        expected = self.sign(signed.receipt)
        return hmac.compare_digest(expected.signature, signed.signature)


def _target_filter(target: ResourceReference) -> tuple[Any, ...]:
    return (
        GovernanceState.installation_id == target.installation_id,
        GovernanceState.resource_type == target.resource_type,
        GovernanceState.resource_id == target.resource_id,
    )


def _target_key(target: ResourceReference) -> str:
    return digest(target.model_dump(mode="json"))


async def _audit(
    session: AsyncSession,
    command: GovernanceCommand,
    outcome: GovernanceCommandOutcome,
    state: GovernanceState | None,
) -> None:
    await append_outbox(
        session,
        aggregate_type="governance-target",
        aggregate_id=state.id if state is not None else _target_key(command.target),
        event_type=f"governance.{command.command_type.value}.{outcome.status}/v1",
        payload={
            "command_id": command.command_id,
            "sequence": command.sequence,
            "reason": outcome.reason,
            "target_digest": _target_key(command.target),
        },
        version=int(state.version) if state is not None else 1,
    )


async def _reject(
    session: AsyncSession,
    command: GovernanceCommand,
    reason: str,
    state: GovernanceState | None,
) -> GovernanceCommandOutcome:
    outcome = GovernanceCommandOutcome(
        command_id=command.command_id,
        sequence=command.sequence,
        status="rejected",
        reason=reason,
    )
    await _audit(session, command, outcome, state)
    return outcome


async def inventory_owned_copies(
    session: AsyncSession, target: ResourceReference
) -> OwnedCopyInventory:
    reminders = (
        await session.execute(
            select(Reminder).where(
                Reminder.subject_installation_id == target.installation_id,
                Reminder.subject_resource_type == target.resource_type,
                Reminder.subject_resource_id == target.resource_id,
            )
        )
    ).scalars().all()
    reminder_ids = sorted(row.id for row in reminders)
    obligations: Sequence[RecipientObligation] = []
    if reminder_ids:
        obligations = (
            await session.execute(
                select(RecipientObligation).where(
                    RecipientObligation.reminder_id.in_(reminder_ids)
                )
            )
        ).scalars().all()
    obligation_ids = sorted(row.id for row in obligations)
    occurrence_ids: list[str] = []
    if obligation_ids:
        occurrence_ids = sorted(
            (
                await session.execute(
                    select(RecipientOccurrenceRecord.occurrence_id).where(
                        RecipientOccurrenceRecord.obligation_id.in_(obligation_ids)
                    )
                )
            ).scalars()
        )
    return OwnedCopyInventory(
        reminder_count=len(reminder_ids),
        obligation_count=len(obligation_ids),
        inventory_digest=digest(
            {
                "reminder_ids": reminder_ids,
                "obligation_ids": obligation_ids,
                "occurrence_ids": occurrence_ids,
            }
        ),
    )


async def apply_governance_command(
    session: AsyncSession, command: GovernanceCommand
) -> GovernanceCommandOutcome:
    """Validate and stage one command. The caller commits state and audit atomically."""
    command_payload = command.model_dump(mode="json")
    command_digest = digest(command_payload)
    duplicate = (
        await session.execute(
            select(GovernanceCommandRecord).where(
                GovernanceCommandRecord.command_id == command.command_id
            )
        )
    ).scalar_one_or_none()
    if duplicate is not None:
        if duplicate.command_digest == command_digest:
            return GovernanceCommandOutcome.model_validate(duplicate.outcome_payload)
        return await _reject(session, command, "command_id_conflict", None)

    state = (
        await session.execute(select(GovernanceState).where(*_target_filter(command.target)))
    ).scalar_one_or_none()
    expected_sequence = 1 if state is None else int(state.last_sequence) + 1
    if command.sequence < expected_sequence:
        return await _reject(session, command, "stale_sequence", state)
    if command.sequence > expected_sequence:
        return await _reject(session, command, "gapped_sequence", state)

    if state is None:
        state = GovernanceState(
            installation_id=command.target.installation_id,
            resource_type=command.target.resource_type,
            resource_id=command.target.resource_id,
        )
        session.add(state)
        await session.flush()

    kind = command.command_type
    reason: str | None = None
    inventory: OwnedCopyInventory | None = None
    status = "accepted"
    if kind == GovernanceCommandType.withdraw_access:
        if state.access_withdrawn:
            reason = "access_already_withdrawn"
        else:
            state.access_withdrawn = True
    elif kind == GovernanceCommandType.apply_hold:
        if state.hold_active:
            reason = "hold_already_active"
        else:
            state.hold_active = True
    elif kind == GovernanceCommandType.release_hold:
        if not state.hold_active:
            reason = "hold_not_active"
        else:
            state.hold_active = False
    elif kind == GovernanceCommandType.inventory_owned_copies:
        inventory = await inventory_owned_copies(session, command.target)
        status = "completed"
    elif kind == GovernanceCommandType.purge_owned_copies:
        if not state.access_withdrawn:
            reason = "access_not_withdrawn"
        elif state.hold_active:
            reason = "hold_active"
        elif state.purge_status in {"pending", "indeterminate", "completed"}:
            reason = "purge_already_requested"
        else:
            state.purge_status = "pending"

    if reason is not None:
        if state.last_sequence == 0:
            await session.delete(state)
            state = None
        return await _reject(session, command, reason, state)

    state.last_sequence = command.sequence
    state.version += 1
    outcome = GovernanceCommandOutcome(
        command_id=command.command_id,
        sequence=command.sequence,
        status=status,
        inventory=inventory,
    )
    session.add(
        GovernanceCommandRecord(
            governance_state_id=state.id,
            command_id=command.command_id,
            sequence=command.sequence,
            command_type=kind.value,
            command_digest=command_digest,
            outcome_payload=outcome.model_dump(mode="json"),
        )
    )
    await _audit(session, command, outcome, state)
    return outcome


async def assert_access_allowed(session: AsyncSession, target: ResourceReference) -> None:
    state = (
        await session.execute(select(GovernanceState).where(*_target_filter(target)))
    ).scalar_one_or_none()
    if state is not None and state.access_withdrawn:
        raise GovernanceAccessDenied(f"access withdrawn for target {_target_key(target)}")


async def reconcile_purge(
    session: AsyncSession,
    target: ResourceReference,
    *,
    signer: HmacReceiptSigner,
    now: datetime.datetime,
) -> SignedOwnerPurgeReceipt | None:
    """Retry a pending/indeterminate purge and persist a verified signed receipt."""
    state = (
        await session.execute(select(GovernanceState).where(*_target_filter(target)))
    ).scalar_one_or_none()
    if state is None or state.purge_status not in {"pending", "indeterminate"}:
        return None
    if state.hold_active:
        return None
    command = (
        await session.execute(
            select(GovernanceCommandRecord).where(
                GovernanceCommandRecord.governance_state_id == state.id,
                GovernanceCommandRecord.command_type
                == GovernanceCommandType.purge_owned_copies.value,
            )
        )
    ).scalar_one()
    inventory = await inventory_owned_copies(session, target)
    receipt = OwnerPurgeReceipt(
        command_id=command.command_id,
        sequence=int(command.sequence),
        target=target,
        inventory_digest=inventory.inventory_digest,
        purged_at=now,
    )
    signed = signer.sign(receipt)
    if not signer.verify(signed):
        state.purge_status = "indeterminate"
        state.version += 1
        await append_outbox(
            session,
            aggregate_type="governance-target",
            aggregate_id=state.id,
            event_type="governance.purge_owned_copies.indeterminate/v1",
            payload={"command_id": command.command_id, "reason": "invalid_receipt_signature"},
            version=int(state.version),
        )
        return None

    reminder_ids = (
        await session.execute(
            select(Reminder.id).where(
                Reminder.subject_installation_id == target.installation_id,
                Reminder.subject_resource_type == target.resource_type,
                Reminder.subject_resource_id == target.resource_id,
            )
        )
    ).scalars().all()
    if reminder_ids:
        obligation_ids = (
            await session.execute(
                select(RecipientObligation.id).where(
                    RecipientObligation.reminder_id.in_(reminder_ids)
                )
            )
        ).scalars().all()
        occurrence_ids: list[str] = []
        if obligation_ids:
            occurrence_ids = list(
                (
                    await session.execute(
                        select(RecipientOccurrenceRecord.occurrence_id).where(
                            RecipientOccurrenceRecord.obligation_id.in_(obligation_ids)
                        )
                    )
                ).scalars()
            )
        if occurrence_ids:
            await session.execute(
                delete(WorkOutboxRecord).where(
                    WorkOutboxRecord.occurrence_id.in_(occurrence_ids)
                )
            )
            await session.execute(
                delete(BusinessAcknowledgement).where(
                    BusinessAcknowledgement.occurrence_id.in_(occurrence_ids)
                )
            )
            await session.execute(
                delete(AcknowledgementNonce).where(
                    AcknowledgementNonce.occurrence_id.in_(occurrence_ids)
                )
            )
            await session.execute(
                delete(RecipientOccurrenceRecord).where(
                    RecipientOccurrenceRecord.occurrence_id.in_(occurrence_ids)
                )
            )
        await session.execute(
            delete(RecipientObligation).where(RecipientObligation.reminder_id.in_(reminder_ids))
        )
        await session.execute(delete(Reminder).where(Reminder.id.in_(reminder_ids)))
    state.purge_status = "completed"
    state.version += 1
    session.add(
        OwnerPurgeReceiptRecord(
            governance_state_id=state.id,
            command_id=command.command_id,
            receipt_digest=digest(receipt.model_dump(mode="json")),
            key_id=signed.key_id,
            signature=signed.signature,
            purged_at=now,
        )
    )
    await append_outbox(
        session,
        aggregate_type="governance-target",
        aggregate_id=state.id,
        event_type="governance.purge_owned_copies.completed/v1",
        payload={
            "command_id": command.command_id,
            "receipt_digest": digest(receipt.model_dump(mode="json")),
        },
        version=int(state.version),
    )
    return signed
