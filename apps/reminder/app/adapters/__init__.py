"""Adapters between the Reminder App's outbox and Temporal.

Neither adapter owns Reminder state. The Orchestration Adapter translates Reminder
Lifecycle Events into workflow starts, reschedules, and cancels (ADR 0090). The
Delivery Correlation Adapter turns WhatsApp's Channel Message Events into signals on
the owning workflow (ADR 0100). Both consume at-least-once, deduplicate through a
Consumer Inbox, and are safe to run repeatedly: a relayed event never does its work
twice, and a stale event never overrides a newer one.
"""

from __future__ import annotations

from typing import Any, Protocol

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from apps.reminder.app.database.models import ConsumerInbox, Occurrence, OutboxRecord
from apps.reminder.app.occurrence import workflow_id_for
from contracts.v1.delivery import ChannelMessageEvent


class TemporalPort(Protocol):
    """What the adapters need from Temporal. Satisfied by the real client or a fake."""

    async def start(
        self, workflow_id: str, occurrence_id: str, fire_at: Any, version: int
    ) -> None: ...
    async def signal_reschedule(self, workflow_id: str, fire_at: Any, version: int) -> None: ...
    async def signal_cancel(self, workflow_id: str) -> None: ...
    async def signal_outcome(self, workflow_id: str, outcome: str, event_id: str) -> None: ...


class EventSource(Protocol):
    """Something that publishes Channel Message Events: the fake's ``outbox``."""

    @property
    def outbox(self) -> list[ChannelMessageEvent]: ...


ORCHESTRATION_CONSUMER = "reminder.orchestration-adapter"
CORRELATION_CONSUMER = "reminder.delivery-correlation-adapter"

PLANNED = "reminder.recipient-occurrence.planned/v1"
RESCHEDULED = "reminder.recipient-occurrence.rescheduled/v1"
CANCELLED = "reminder.recipient-occurrence.cancelled/v1"


class OrchestrationAdapter:
    """Starts, updates, or cancels one workflow per occurrence from Lifecycle Events."""

    consumer_id = ORCHESTRATION_CONSUMER

    def __init__(self, *, sessions: async_sessionmaker[AsyncSession], temporal: TemporalPort):
        self._sessions = sessions
        self._temporal = temporal

    async def relay_once(self, session: AsyncSession) -> int:
        """Apply every unrelayed orchestration event once. Returns the number applied."""
        applied = 0
        pending = await self._pending(session)
        for record in pending:
            await self._receive(session, record)
            await self._apply(session, record)
            await self._mark_applied(session, record)
            applied += 1
        return applied

    async def _pending(self, session: AsyncSession) -> list[OutboxRecord]:
        handled = select(ConsumerInbox.event_id).where(
            ConsumerInbox.consumer_id == self.consumer_id
        )
        rows = await session.execute(
            select(OutboxRecord)
            .where(
                OutboxRecord.aggregate_type == "recipient_occurrence",
                OutboxRecord.event_type.in_([PLANNED, RESCHEDULED, CANCELLED]),
                OutboxRecord.id.not_in(handled),
            )
            .order_by(OutboxRecord.created_at, OutboxRecord.version)
        )
        return list(rows.scalars())

    async def _receive(self, session: AsyncSession, record: OutboxRecord) -> None:
        session.add(
            ConsumerInbox(
                consumer_id=self.consumer_id,
                event_id=record.id,
                status="work_pending",
            )
        )

    async def _apply(self, session: AsyncSession, record: OutboxRecord) -> None:
        occurrence = await session.get(Occurrence, record.aggregate_id)
        if occurrence is None:
            return
        workflow_id = workflow_id_for(occurrence.id)
        if record.event_type == PLANNED:
            await self._temporal.start(
                workflow_id, occurrence.id, occurrence.fire_at_utc, occurrence.schedule_version
            )
        elif record.event_type == RESCHEDULED:
            await self._temporal.signal_reschedule(
                workflow_id, occurrence.fire_at_utc, occurrence.schedule_version
            )
        elif record.event_type == CANCELLED:
            await self._temporal.signal_cancel(workflow_id)

    async def _mark_applied(self, session: AsyncSession, record: OutboxRecord) -> None:
        await session.execute(
            update(ConsumerInbox)
            .where(
                ConsumerInbox.consumer_id == self.consumer_id,
                ConsumerInbox.event_id == record.id,
            )
            .values(status="applied", applied_version=record.version)
        )


class DeliveryCorrelationAdapter:
    """Signals the owning workflow for each Channel Message Event, once."""

    consumer_id = CORRELATION_CONSUMER

    def __init__(
        self,
        *,
        sessions: async_sessionmaker[AsyncSession],
        temporal: TemporalPort,
        source: EventSource | None = None,
    ):
        self._sessions = sessions
        self._temporal = temporal
        self._source = source

    async def consume(self, session: AsyncSession, event: ChannelMessageEvent) -> bool:
        """Apply one provider event. Returns False if it was a duplicate."""
        seen = (
            await session.execute(
                select(ConsumerInbox).where(
                    ConsumerInbox.consumer_id == self.consumer_id,
                    ConsumerInbox.event_id == event.event_id,
                )
            )
        ).scalar_one_or_none()
        if seen is not None:
            return False

        occurrence = (
            await session.execute(
                select(Occurrence).where(Occurrence.id == event.business_reference)
            )
        ).scalar_one_or_none()
        if occurrence is None:
            return False

        await self._temporal.signal_outcome(
            workflow_id_for(occurrence.id), event.outcome, event.event_id
        )
        session.add(
            ConsumerInbox(consumer_id=self.consumer_id, event_id=event.event_id, status="applied")
        )
        return True

    async def relay_once(self, session: AsyncSession) -> int:
        """Drain the Channel Message Events the configured source has published.

        The real platform delivers these through the Event Backbone; in this repository
        the fake WhatsApp's outbox stands in for it.
        """
        applied = 0
        if self._source is not None:
            for event in list(self._source.outbox):
                if await self.consume(session, event):
                    applied += 1
        return applied
