"""Adapters between the Reminder App's outbox and Temporal.

Neither adapter owns Reminder state. The Orchestration Adapter translates Reminder
Lifecycle Events into workflow starts, reschedules, and cancels (ADR 0090). The
Delivery Correlation Adapter turns WhatsApp's Channel Message Events into signals on
the owning workflow (ADR 0100). Both consume at-least-once, deduplicate through a
Consumer Inbox, and are safe to run repeatedly: a relayed event never does its work
twice, and a stale event never overrides a newer one.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Protocol

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from apps.reminder.app.adapters.http import (
    HttpContactAdapter,
    HttpERPAdapter,
    HttpEventBackboneAdapter,
    HttpEvidenceStoreAdapter,
    HttpGatewayAdapter,
    HttpWhatsAppAdapter,
    build_http_adapters,
)
from apps.reminder.app.database.models import ConsumerInbox, Occurrence, OutboxRecord
from apps.reminder.app.occurrence import workflow_id_for
from contracts.v1.delivery import ChannelMessageEvent, ProviderOutcome


class TemporalPort(Protocol):
    """What the adapters need from Temporal. Satisfied by the real client or a fake."""

    async def start(
        self, workflow_id: str, occurrence_id: str, fire_at: Any, version: int
    ) -> Any: ...
    async def signal_reschedule(self, workflow_id: str, fire_at: Any, version: int) -> None: ...
    async def signal_cancel(self, workflow_id: str) -> None: ...
    async def signal_outcome(
        self, workflow_id: str, outcome: ProviderOutcome, event_id: str
    ) -> None: ...
    async def signal_acknowledged(self, workflow_id: str) -> None: ...


class EventSource(Protocol):
    """Something that publishes Channel Message Events: the fake's ``outbox``."""

    @property
    def outbox(self) -> list[ChannelMessageEvent]: ...


ORCHESTRATION_CONSUMER = "reminder.orchestration-adapter"
CORRELATION_CONSUMER = "reminder.delivery-correlation-adapter"

logger = logging.getLogger(__name__)

PLANNED = "reminder.recipient-occurrence.planned/v1"
RESCHEDULED = "reminder.recipient-occurrence.rescheduled/v1"
CANCELLED = "reminder.recipient-occurrence.cancelled/v1"


class OrchestrationAdapter:
    """Starts, updates, or cancels one workflow per occurrence from Lifecycle Events."""

    consumer_id = ORCHESTRATION_CONSUMER

    def __init__(self, *, sessions: async_sessionmaker[AsyncSession], temporal: TemporalPort):
        self._sessions = sessions
        self._temporal = temporal

    #: Fan-out is concurrent but bounded (ADR 0105): this many workflow operations
    #: may be in flight to Temporal at once during one relay pass.
    FAN_OUT_CONCURRENCY = 16

    async def relay_once(self, session: AsyncSession) -> int:
        """Relay every unrelayed orchestration event. Returns the number applied.

        Two phases (ADR 0090): every pending event is received durably first and
        committed before any effect, so a crash never loses work; application then
        proceeds under a version fence per aggregate - a stale event is marked
        applied without doing its work, and a version gap quarantines the row for
        operator reconciliation rather than guessing.
        """
        await self._receive_pending(session)
        await session.commit()

        pending = await self._unapplied(session)
        if not pending:
            return 0
        records = {
            r.id: r
            for r in (
                await session.execute(
                    select(OutboxRecord).where(OutboxRecord.id.in_([i.event_id for i in pending]))
                )
            ).scalars()
        }
        work: list[tuple[ConsumerInbox, OutboxRecord, Occurrence]] = []
        quarantined = 0
        for receipt in pending:
            record = records.get(receipt.event_id)
            if record is None:
                continue
            highest = await self._highest_applied(session, record.aggregate_id)
            if record.version <= highest:
                await self._mark(session, receipt, "applied", record.version)
            elif record.version > highest + 1:
                await self._mark(session, receipt, "quarantined", record.version)
                logger.warning(
                    "quarantined event %s for %s: version %d follows %d",
                    record.id, record.aggregate_id, record.version, highest,
                )
                quarantined += 1
            else:
                occurrence = await session.get(Occurrence, record.aggregate_id)
                if occurrence is not None:
                    work.append((receipt, record, occurrence))
        await session.commit()

        # Fan-out runs concurrently but bounded; the fire instants were read above,
        # because the event rows carry only digests (ADR 0029).
        sem = asyncio.Semaphore(self.FAN_OUT_CONCURRENCY)

        async def run(item: tuple[ConsumerInbox, OutboxRecord, Occurrence]) -> None:
            _, record, occurrence = item
            async with sem:
                await self._apply(record, occurrence)

        await asyncio.gather(*(run(item) for item in work))
        for receipt, record, _ in work:
            await self._mark(session, receipt, "applied", record.version)
        await session.commit()
        return len(work)

    async def _receive_pending(self, session: AsyncSession) -> None:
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
        for record in rows.scalars():
            session.add(
                ConsumerInbox(
                    consumer_id=self.consumer_id,
                    event_id=record.id,
                    aggregate_id=record.aggregate_id,
                    status="work_pending",
                )
            )

    async def _unapplied(self, session: AsyncSession) -> list[ConsumerInbox]:
        rows = await session.execute(
            select(ConsumerInbox).where(
                ConsumerInbox.consumer_id == self.consumer_id,
                ConsumerInbox.status == "work_pending",
            )
        )
        return list(rows.scalars())

    async def _highest_applied(self, session: AsyncSession, aggregate_id: str) -> int:
        row = await session.execute(
            select(func.max(ConsumerInbox.applied_version)).where(
                ConsumerInbox.consumer_id == self.consumer_id,
                ConsumerInbox.aggregate_id == aggregate_id,
                ConsumerInbox.status == "applied",
            )
        )
        return int(row.scalar_one() or 0)

    async def _apply(self, record: OutboxRecord, occurrence: Occurrence) -> None:
        workflow_id = workflow_id_for(record.aggregate_id)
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

    async def _mark(
        self, session: AsyncSession, receipt: ConsumerInbox, status: str, version: int
    ) -> None:
        await session.execute(
            update(ConsumerInbox)
            .where(
                ConsumerInbox.consumer_id == self.consumer_id,
                ConsumerInbox.event_id == receipt.event_id,
            )
            .values(status=status, applied_version=version)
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

__all__ = [
    "HttpContactAdapter",
    "HttpERPAdapter",
    "HttpEventBackboneAdapter",
    "HttpEvidenceStoreAdapter",
    "HttpGatewayAdapter",
    "HttpWhatsAppAdapter",
    "build_http_adapters",
]
