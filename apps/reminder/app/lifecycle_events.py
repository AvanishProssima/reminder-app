"""Lifecycle Event publication and orchestration-adapter intake."""

from __future__ import annotations

import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from apps.reminder.app.database.models import OutboxRecord, WorkOutboxRecord
from apps.reminder.app.dependencies import EventPublisher, EvidenceStore
from apps.reminder.app.event_intake import _cursor_for, _record_delivery
from apps.reminder.app.occurrence_service import load_start_request
from apps.reminder.app.orchestration.adapter import (
    START,
    enqueue_signal,
    enqueue_start,
    replace_pending_start,
)
from contracts.v1.dependencies import EventDelivery, EventEnvelope, EventPublishRequest
from contracts.v1.identifiers import ResourceReference
from contracts.v1.orchestration import SignalOccurrenceRequest


def _aware(value: datetime.datetime) -> datetime.datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=datetime.UTC)
    return value.astimezone(datetime.UTC)


class LifecycleEventPublisher:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        publisher: EventPublisher,
    ) -> None:
        self.sessions = sessions
        self.publisher = publisher

    async def drain_once(self, *, logical_time: datetime.datetime, limit: int = 100) -> int:
        published = 0
        async with self.sessions() as session:
            rows = (
                await session.execute(
                    select(OutboxRecord)
                    .where(
                        OutboxRecord.aggregate_type == "recipient-occurrence",
                        OutboxRecord.publication_status == "pending",
                    )
                    .order_by(OutboxRecord.created_at)
                    .limit(limit)
                )
            ).scalars().all()
            for row in rows:
                envelope = EventEnvelope(
                    event_id=f"reminder:{row.id}",
                    event_type=row.event_type,
                    aggregate=ResourceReference(
                        installation_id="reminder",
                        resource_type="reminder.recipient-occurrence/v1",
                        resource_id=row.aggregate_id,
                    ),
                    aggregate_version=int(row.version),
                    occurred_at=_aware(row.created_at),
                    published_at=logical_time,
                    payload_evidence_digest=row.payload_digest,
                )
                request = EventPublishRequest(
                    request_id=envelope.event_id,
                    request_fingerprint="",
                    envelope=envelope,
                )
                request = request.model_copy(
                    update={"request_fingerprint": request.expected_fingerprint()}
                )
                result = await self.publisher.publish(request)
                if result.accepted:
                    row.publication_status = "published"
                    row.published_at = logical_time
                    published += 1
                else:
                    row.publication_attempts += 1
            await session.commit()
        return published


class OrchestrationLifecycleIntake:
    """Consume ordered occurrence Lifecycle Events and stage durable Temporal work."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        evidence_store: EvidenceStore,
    ) -> None:
        self.sessions = sessions
        self.evidence_store = evidence_store

    async def consume(
        self, delivery: EventDelivery, *, logical_time: datetime.datetime
    ) -> str:
        async with self.sessions() as session:
            row, duplicate = await _record_delivery(session, delivery)
            if duplicate and row.status in {"applied", "stale"}:
                await session.commit()
                return "duplicate"
            if not duplicate:
                await session.commit()
            cursor = await _cursor_for(session, delivery)
            version = delivery.envelope.aggregate_version
            if (
                cursor.last_applied_version == 0
                and delivery.envelope.event_type == "recipient_occurrence.scheduled/v1"
            ):
                # Occurrence construction transitions planned -> scheduled before its
                # first emitted event, so the stream legitimately starts at version 2.
                cursor.last_applied_version = version - 1
            if version <= cursor.last_applied_version:
                row.status = "stale"
                row.applied_at = logical_time
                await session.commit()
                return "stale"
            if version > cursor.last_applied_version + 1:
                row.status = "gapped"
                row.gap_from_version = int(cursor.last_applied_version) + 1
                row.gap_to_version = version - 1
                await session.commit()
                return "gapped"

            occurrence_id = delivery.envelope.aggregate.resource_id
            if delivery.envelope.event_type == "recipient_occurrence.scheduled/v1":
                request = await load_start_request(session, occurrence_id)
                await enqueue_start(session, request, self.evidence_store)
            elif delivery.envelope.event_type == "recipient_occurrence.rescheduled/v1":
                request = await load_start_request(session, occurrence_id)
                work = await _start_work(session, occurrence_id)
                if work is None:
                    await enqueue_start(session, request, self.evidence_store)
                elif work.status == "pending":
                    await replace_pending_start(session, request, self.evidence_store)
                else:
                    raise ValueError("cannot reschedule an occurrence whose start was delivered")
            elif delivery.envelope.event_type == "recipient_occurrence.cancelled/v1":
                work = await _start_work(session, occurrence_id)
                if work is not None and work.status == "pending":
                    work.status = "cancelled"
                    work.version += 1
                elif work is not None and work.status == "delivered":
                    await enqueue_signal(
                        session,
                        SignalOccurrenceRequest(
                            command_id=f"cancel:{occurrence_id}:{version}",
                            occurrence_id=occurrence_id,
                            signal="cancel",
                        ),
                        self.evidence_store,
                    )

            cursor.last_applied_version = version
            row.status = "applied"
            row.applied_at = logical_time
            await session.commit()
            return "applied"


async def _start_work(
    session: AsyncSession, occurrence_id: str
) -> WorkOutboxRecord | None:
    return (
        await session.execute(
            select(WorkOutboxRecord).where(
                WorkOutboxRecord.occurrence_id == occurrence_id,
                WorkOutboxRecord.command_type == START,
            )
        )
    ).scalar_one_or_none()
