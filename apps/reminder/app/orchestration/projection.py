"""Idempotent SQL projection for Temporal workflow state changes."""

from __future__ import annotations

import datetime
import secrets

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from apps.reminder.app import occurrence as fsm
from apps.reminder.app.database.models import (
    AcknowledgementNonce,
    RecipientObligation,
    RecipientOccurrenceRecord,
)
from apps.reminder.app.occurrence_service import advance_occurrence, cross_effect_boundary
from apps.reminder.app.orchestration.workflow import ProjectionInput
from contracts.v1.canonical import digest
from contracts.v1.occurrence import RecipientOccurrence, RecipientOccurrenceState


def _provider_projection(
    occurrence: RecipientOccurrence, state: str
) -> RecipientOccurrence:
    if occurrence.state == RecipientOccurrenceState.delivery_pending:
        return fsm.apply_provider_outcome(occurrence, state)  # type: ignore[arg-type]
    return fsm.progress_evidence(occurrence, state)  # type: ignore[arg-type]


class SqlWorkflowProjector:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def issue_action(self, occurrence_id: str, expires_at: str) -> str:
        async with self.sessions() as session:
            occurrence = (
                await session.execute(
                    select(RecipientOccurrenceRecord).where(
                        RecipientOccurrenceRecord.occurrence_id == occurrence_id
                    )
                )
            ).scalar_one()
            obligation = await session.get(RecipientObligation, occurrence.obligation_id)
            if obligation is None:
                raise ValueError("occurrence obligation is missing")
            existing = (
                await session.execute(
                    select(AcknowledgementNonce).where(
                        AcknowledgementNonce.occurrence_id == occurrence_id,
                        AcknowledgementNonce.status == "pending",
                    )
                )
            ).scalars().first()
            if existing is not None:
                return existing.action_digest
            nonce_value = secrets.token_urlsafe(16)
            expiry = datetime.datetime.fromisoformat(expires_at)
            action_digest = digest(
                {
                    "action": "acknowledge",
                    "expires_at": expiry.isoformat(),
                    "nonce": nonce_value,
                    "occurrence_id": occurrence_id,
                    "person_installation_id": obligation.person_installation_id,
                    "person_resource_id": obligation.person_resource_id,
                }
            )
            session.add(
                AcknowledgementNonce(
                    occurrence_id=occurrence_id,
                    obligation_id=occurrence.obligation_id,
                    nonce=nonce_value,
                    permitted_person_installation_id=(
                        obligation.person_installation_id
                    ),
                    permitted_person_resource_id=obligation.person_resource_id,
                    action_digest=action_digest,
                    status="pending",
                    issued_at=expiry - datetime.timedelta(days=7),
                    expires_at=expiry,
                )
            )
            await session.commit()
            return action_digest

    async def project(self, request: ProjectionInput) -> None:
        async with self.sessions() as session:
            current = (
                await session.execute(
                    select(RecipientOccurrenceRecord).where(
                        RecipientOccurrenceRecord.occurrence_id == request.occurrence_id
                    )
                )
            ).scalar_one()
            if current.state == request.state:
                return
            if request.state == "revalidating":
                await advance_occurrence(
                    session, request.occurrence_id, fsm.begin_revalidation, "revalidating"
                )
            elif request.state == "ready":
                await advance_occurrence(session, request.occurrence_id, fsm.mark_ready, "ready")
            elif request.state == "effect_releasing":
                if (
                    not request.intent_digest
                    or not request.invocation_id
                    or not request.boundary_at
                ):
                    raise ValueError("effect-boundary projection is incomplete")
                await cross_effect_boundary(
                    session,
                    request.occurrence_id,
                    intent_digest=request.intent_digest,
                    invocation_id=request.invocation_id,
                    boundary_at=datetime.datetime.fromisoformat(request.boundary_at),
                )
            elif request.state == "delivery_pending":
                await advance_occurrence(
                    session,
                    request.occurrence_id,
                    fsm.mark_delivery_pending,
                    "delivery_pending",
                )
            elif request.state in {"provider_accepted", "delivered", "read", "failed"}:
                state = request.state
                if current.state == "effect_releasing":
                    await advance_occurrence(
                        session,
                        request.occurrence_id,
                        fsm.mark_delivery_pending,
                        "delivery_pending",
                    )
                await advance_occurrence(
                    session,
                    request.occurrence_id,
                    lambda occurrence: _provider_projection(occurrence, state),
                    state,
                )
            elif request.state == "indeterminate":
                await advance_occurrence(
                    session,
                    request.occurrence_id,
                    fsm.mark_indeterminate,
                    "indeterminate",
                )
            elif request.state == "suppressed":
                await advance_occurrence(
                    session, request.occurrence_id, fsm.suppress, "suppressed"
                )
            elif request.state == "cancelled":
                await advance_occurrence(
                    session, request.occurrence_id, fsm.cancel, "cancelled"
                )
            await session.commit()
