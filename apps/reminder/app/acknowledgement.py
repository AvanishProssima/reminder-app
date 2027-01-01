"""Business Acknowledgement via Explicit Acknowledgement Action (ADR 0095/0096).

Reminder owns the single-use nonce ledger and atomically consumes it while creating a
Business Acknowledgement. Free text has no path here — only a structured action bound
to the exact occurrence, action, expiry, and nonce, combined with a Contact-verified
identity proof.
"""

from __future__ import annotations

import datetime
import secrets

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.reminder.app import occurrence as occurrence_fsm
from apps.reminder.app.audit import append_outbox
from apps.reminder.app.database.models import (
    AcknowledgementNonce,
    BusinessAcknowledgement,
    RecipientObligation,
    RecipientOccurrenceRecord,
    Reminder,
)
from apps.reminder.app.dependencies import EvidenceStore
from apps.reminder.app.governance import assert_access_allowed
from apps.reminder.app.occurrence_service import _domain, _project, _target
from apps.reminder.app.orchestration.adapter import enqueue_signal
from contracts.v1.acknowledgement import (
    AcknowledgementIdentityProof,
    AcknowledgeResult,
    ExplicitAcknowledgementAction,
)
from contracts.v1.orchestration import SignalOccurrenceRequest


async def issue_nonce(
    session: AsyncSession,
    *,
    occurrence_id: str,
    obligation_id: str,
    permitted_person_resource_id: str,
    permitted_person_installation_id: str = "contact",
    action_digest: str,
    issued_at: datetime.datetime,
    expires_at: datetime.datetime,
    delegate_authorized: bool = False,
) -> AcknowledgementNonce:
    record = AcknowledgementNonce(
        occurrence_id=occurrence_id,
        obligation_id=obligation_id,
        nonce=secrets.token_urlsafe(16),
        permitted_person_resource_id=permitted_person_resource_id,
        permitted_person_installation_id=permitted_person_installation_id,
        delegate_authorized=delegate_authorized,
        action_digest=action_digest,
        status="pending",
        issued_at=issued_at,
        expires_at=expires_at,
    )
    session.add(record)
    await session.flush()
    return record


async def acknowledge(
    session: AsyncSession,
    action: ExplicitAcknowledgementAction,
    proof: AcknowledgementIdentityProof,
    *,
    now: datetime.datetime,
    evidence_store: EvidenceStore | None = None,
) -> AcknowledgeResult:
    result = await session.execute(
        select(AcknowledgementNonce).where(AcknowledgementNonce.nonce == action.nonce)
    )
    nonce = result.scalar_one_or_none()

    if nonce is None:
        return AcknowledgeResult(
            occurrence_id=action.occurrence_id, status="rejected_unknown_nonce", satisfied=False
        )
    if (
        nonce.occurrence_id != action.occurrence_id
        or nonce.action_digest != action.action_digest
        or _aware(nonce.expires_at) != _aware(action.expires_at)
    ):
        return AcknowledgeResult(
            occurrence_id=action.occurrence_id, status="rejected_action_mismatch", satisfied=False
        )
    if nonce.status == "consumed":
        return AcknowledgeResult(
            occurrence_id=action.occurrence_id, status="rejected_already_used", satisfied=False
        )
    if (
        nonce.status == "expired"
        or now > _aware(action.expires_at)
        or now > _aware(nonce.expires_at)
    ):
        return AcknowledgeResult(
            occurrence_id=action.occurrence_id, status="rejected_expired", satisfied=False
        )
    if not _identity_ok(nonce, proof):
        return AcknowledgeResult(
            occurrence_id=action.occurrence_id, status="rejected_wrong_sender", satisfied=False
        )

    reminder: Reminder | None = None
    occurrence = (
        await session.execute(
            select(RecipientOccurrenceRecord).where(
                RecipientOccurrenceRecord.occurrence_id == nonce.occurrence_id
            )
        )
    ).scalar_one_or_none()
    if occurrence is not None:
        reminder = await session.get(Reminder, occurrence.reminder_id)
        if reminder is None:
            raise ValueError("acknowledgement occurrence reminder is missing")
        await assert_access_allowed(session, _target(reminder))

    nonce.status = "consumed"
    nonce.consumed_at = now
    nonce.version += 1
    session.add(
        BusinessAcknowledgement(
            occurrence_id=nonce.occurrence_id,
            obligation_id=nonce.obligation_id,
            person_resource_id=proof.person.resource_id,
            action_digest=action.action_digest,
            nonce=action.nonce,
            acknowledged_at=now,
            version=1,
        )
    )
    obligation = await session.get(RecipientObligation, nonce.obligation_id)
    if obligation is not None and obligation.status != "satisfied":
        obligation.status = "satisfied"
        obligation.version += 1
    if occurrence is not None:
        assert reminder is not None
        before = int(occurrence.version)
        _project(occurrence, occurrence_fsm.satisfy(_domain(occurrence, reminder)))
        occurrence.terminal_at = now
        if int(occurrence.version) != before:
            await append_outbox(
                session,
                aggregate_type="recipient-occurrence",
                aggregate_id=occurrence.occurrence_id,
                event_type="recipient_occurrence.satisfied/v1",
                payload={"occurrence_id": occurrence.occurrence_id},
                version=int(occurrence.version),
            )
        await append_outbox(
            session,
            aggregate_type="business-acknowledgement",
            aggregate_id=occurrence.occurrence_id,
            event_type="business_acknowledgement.recorded/v1",
            payload={
                "occurrence_id": occurrence.occurrence_id,
                "proof_digest": proof.proof_digest,
                "action_digest": action.action_digest,
            },
            version=1,
        )
        if evidence_store is None:
            raise ValueError("durable acknowledgement signalling requires an evidence store")
        await enqueue_signal(
            session,
            SignalOccurrenceRequest(
                command_id=f"ack:{occurrence.occurrence_id}:{action.action_digest}",
                occurrence_id=occurrence.occurrence_id,
                signal="business_acknowledged",
            ),
            evidence_store,
        )

    return AcknowledgeResult(
        occurrence_id=action.occurrence_id, status="acknowledged", satisfied=True
    )


def _identity_ok(nonce: AcknowledgementNonce, proof: AcknowledgementIdentityProof) -> bool:
    if (
        proof.person.installation_id == nonce.permitted_person_installation_id
        and proof.person.resource_id == nonce.permitted_person_resource_id
    ):
        return True
    return bool(proof.is_delegate and nonce.delegate_authorized)


def _aware(dt: datetime.datetime) -> datetime.datetime:
    """Normalize a possibly-naive DB datetime to aware UTC (sqlite drops tzinfo)."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=datetime.UTC)
    return dt
