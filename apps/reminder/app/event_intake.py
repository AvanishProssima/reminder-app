"""Persistent, ordered Event intake for event-triggered Automations."""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from apps.reminder.app.automation import AutomationCoordinator, AutomationOutcome
from apps.reminder.app.database.models import AggregateEventCursor, EventInboxRecord
from contracts.v1.dependencies import EventDelivery
from contracts.v1.release import AutomationBinding, PolicyRelease

IntakeStatus = Literal["applied", "duplicate", "stale", "gapped", "recovered"]


@dataclass(frozen=True)
class EventIntakeOutcome:
    status: IntakeStatus
    automation: AutomationOutcome | None = None


def _aware(value: datetime.datetime) -> datetime.datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=datetime.UTC)
    return value.astimezone(datetime.UTC)


async def _cursor_for(
    session: AsyncSession, delivery: EventDelivery
) -> AggregateEventCursor:
    aggregate = delivery.envelope.aggregate
    cursor = (
        await session.execute(
            select(AggregateEventCursor).where(
                AggregateEventCursor.aggregate_installation_id == aggregate.installation_id,
                AggregateEventCursor.aggregate_resource_type == aggregate.resource_type,
                AggregateEventCursor.aggregate_resource_id == aggregate.resource_id,
            )
        )
    ).scalar_one_or_none()
    if cursor is None:
        cursor = AggregateEventCursor(
            aggregate_installation_id=aggregate.installation_id,
            aggregate_resource_type=aggregate.resource_type,
            aggregate_resource_id=aggregate.resource_id,
            last_applied_version=0,
        )
        session.add(cursor)
        await session.flush()
    return cursor


async def _record_delivery(
    session: AsyncSession, delivery: EventDelivery
) -> tuple[EventInboxRecord, bool]:
    envelope = delivery.envelope
    envelope_digest = envelope.content_digest()
    existing = (
        await session.execute(
            select(EventInboxRecord).where(EventInboxRecord.event_id == envelope.event_id)
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.envelope_digest != envelope_digest:
            raise ValueError("event id already exists with different content")
        return existing, True
    row = EventInboxRecord(
        event_id=envelope.event_id,
        envelope_digest=envelope_digest,
        event_type=envelope.event_type,
        aggregate_installation_id=envelope.aggregate.installation_id,
        aggregate_resource_type=envelope.aggregate.resource_type,
        aggregate_resource_id=envelope.aggregate.resource_id,
        aggregate_version=envelope.aggregate_version,
        payload_evidence_digest=envelope.payload_evidence_digest,
        delivery_id=delivery.delivery_id,
        delivery_attempt=delivery.delivery_attempt,
        status="received",
    )
    session.add(row)
    await session.flush()
    return row, False


class AutomationEventIntake:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        coordinator: AutomationCoordinator,
    ) -> None:
        self.sessions = sessions
        self.coordinator = coordinator

    async def consume(
        self,
        delivery: EventDelivery,
        *,
        release: PolicyRelease,
        binding: AutomationBinding,
        logical_time: datetime.datetime,
    ) -> EventIntakeOutcome:
        async with self.sessions() as session:
            row, duplicate = await _record_delivery(session, delivery)
            if duplicate and row.status in {"applied", "stale", "recovered"}:
                await session.commit()
                return EventIntakeOutcome("duplicate")
            if not duplicate:
                # Receipt is durable before dependency reads or application work.
                await session.commit()
            cursor = await _cursor_for(session, delivery)
            version = delivery.envelope.aggregate_version
            if version <= cursor.last_applied_version:
                row.status = "stale"
                row.applied_at = logical_time
                await session.commit()
                return EventIntakeOutcome("stale")
            if version > cursor.last_applied_version + 1:
                row.status = "gapped"
                row.gap_from_version = int(cursor.last_applied_version) + 1
                row.gap_to_version = version - 1
                await session.commit()
                return EventIntakeOutcome("gapped")
            automation = await self.coordinator.invoke_event(
                session,
                invocation_id=f"event:{delivery.envelope.event_id}",
                release=release,
                binding=binding,
                subject=delivery.envelope.aggregate,
                logical_time=logical_time,
                minimum_source_version=version,
            )
            cursor.last_applied_version = max(version, automation.source_version)
            row.status = "applied"
            row.applied_at = logical_time
            await session.commit()
            return EventIntakeOutcome("applied", automation)

    async def recover_gap(
        self,
        event_id: str,
        *,
        release: PolicyRelease,
        binding: AutomationBinding,
        logical_time: datetime.datetime,
    ) -> EventIntakeOutcome:
        async with self.sessions() as session:
            row = (
                await session.execute(
                    select(EventInboxRecord).where(EventInboxRecord.event_id == event_id)
                )
            ).scalar_one()
            if row.status != "gapped":
                return EventIntakeOutcome("duplicate")
            delivery = EventDelivery.model_validate(
                {
                    "delivery_id": row.delivery_id,
                    "delivery_attempt": row.delivery_attempt,
                    "envelope": {
                        "event_id": row.event_id,
                        "event_type": row.event_type,
                        "aggregate": {
                            "installation_id": row.aggregate_installation_id,
                            "resource_type": row.aggregate_resource_type,
                            "resource_id": row.aggregate_resource_id,
                        },
                        "aggregate_version": row.aggregate_version,
                        "occurred_at": _aware(row.created_at),
                        "published_at": _aware(row.created_at),
                        "payload_evidence_digest": row.payload_evidence_digest,
                    },
                }
            )
            cursor = await _cursor_for(session, delivery)
            automation = await self.coordinator.invoke_event(
                session,
                invocation_id=f"gap-recovery:{row.event_id}",
                release=release,
                binding=binding,
                subject=delivery.envelope.aggregate,
                logical_time=logical_time,
                minimum_source_version=int(row.aggregate_version),
            )
            cursor.last_applied_version = automation.source_version
            row.status = "recovered"
            row.applied_at = logical_time
            await session.commit()
            return EventIntakeOutcome("recovered", automation)
