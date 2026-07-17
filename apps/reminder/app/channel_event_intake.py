"""Durable normalized channel-event intake and occurrence projection."""

from __future__ import annotations

import datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from apps.reminder.app import occurrence as fsm
from apps.reminder.app.dependencies import EvidenceStore
from apps.reminder.app.event_intake import _record_delivery
from apps.reminder.app.occurrence_service import advance_occurrence
from apps.reminder.app.orchestration.adapter import enqueue_signal
from contracts.v1.channel import ChannelMessageEvent
from contracts.v1.dependencies import EventDelivery
from contracts.v1.orchestration import SignalOccurrenceRequest


class ChannelEventIntake:
    """Deduplicate provider Events before projecting forward-only evidence."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        evidence_store: EvidenceStore,
    ) -> None:
        self.sessions = sessions
        self.evidence_store = evidence_store

    async def consume(
        self,
        delivery: EventDelivery,
        event: ChannelMessageEvent,
        *,
        logical_time: datetime.datetime,
    ) -> str:
        if delivery.envelope.aggregate.resource_id != event.occurrence_id:
            raise ValueError("channel event occurrence mismatch")
        async with self.sessions() as session:
            row, duplicate = await _record_delivery(session, delivery)
            if duplicate and row.status == "applied":
                await session.commit()
                return "duplicate"
            before_status = row.status
            try:
                await advance_occurrence(
                    session,
                    event.occurrence_id,
                    lambda occurrence: fsm.progress_evidence(occurrence, event.kind),
                    event.kind,
                )
            except Exception:
                row.status = before_status
                raise
            await enqueue_signal(
                session,
                SignalOccurrenceRequest(
                    command_id=f"channel:{delivery.envelope.event_id}",
                    occurrence_id=event.occurrence_id,
                    signal="channel_event",
                    payload={
                        "kind": event.kind,
                        "observed_at": event.observed_at.isoformat(),
                        "provider_ref": event.provider_message_ref,
                    },
                ),
                self.evidence_store,
            )
            row.status = "applied"
            row.applied_at = logical_time
            await session.commit()
            return "applied"
