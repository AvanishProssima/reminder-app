from __future__ import annotations

import datetime

from pydantic import JsonValue
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from apps.reminder.app.automation import AutomationCoordinator, audience_selector_digest
from apps.reminder.app.catalog import (
    LOA_WARRANTY_EXPIRY_BINDING,
    LOA_WARRANTY_EXPIRY_RELEASE,
    PO_APPROVAL_PENDING_BINDING,
    PO_APPROVAL_PENDING_RELEASE,
    TENDER_DUE_DATE_BINDING,
    TENDER_DUE_DATE_RELEASE,
)
from apps.reminder.app.database.models import (
    EventInboxRecord,
    OutboxRecord,
    RecipientOccurrenceRecord,
    Reminder,
    WorkOutboxRecord,
)
from apps.reminder.app.dependencies import (
    EvidenceAssembler,
    FakeContact,
    FakeERP,
    FakeEventBackbone,
    FakeEvidenceStore,
)
from apps.reminder.app.event_intake import AutomationEventIntake
from apps.reminder.app.lifecycle_events import (
    LifecycleEventPublisher,
    OrchestrationLifecycleIntake,
)
from contracts.v1.canonical import digest
from contracts.v1.dependencies import ERPProjectionEvidence, EventDelivery, EventEnvelope
from contracts.v1.identifiers import PersonReference, ResourceReference

NOW = datetime.datetime(2026, 7, 18, 9, 0, tzinfo=datetime.UTC)
PERSON = PersonReference(installation_id="contact", resource_id="person-1")


def _subject(resource_type: str, resource_id: str) -> ResourceReference:
    return ResourceReference(
        installation_id="erp",
        resource_type=resource_type,
        resource_id=resource_id,
    )


def _coordinator(
    subject: ResourceReference,
    fields: dict[str, JsonValue],
    binding=PO_APPROVAL_PENDING_BINDING,
    *,
    source_version: int = 1,
    calendar_lookup=None,
) -> tuple[AutomationCoordinator, FakeERP, FakeEvidenceStore]:
    erp = FakeERP()
    erp.add_authoritative_projection(
        ERPProjectionEvidence(
            subject=subject,
            source_version=source_version,
            observed_at=NOW,
            projection_digest=digest(fields),
        ),
        fields,
    )
    contact = FakeContact()
    contact.add_audience(
        subject,
        (PERSON,),
        source_version=1,
        observed_at=NOW,
        selector_digest=audience_selector_digest(binding),
    )
    store = FakeEvidenceStore()
    return (
        AutomationCoordinator(
            erp,
            contact,
            EvidenceAssembler(store),
            calendar_lookup=calendar_lookup,
        ),
        erp,
        store,
    )


def _delivery(subject: ResourceReference, version: int, event_id: str) -> EventDelivery:
    return EventDelivery(
        delivery_id=f"delivery:{event_id}",
        delivery_attempt=1,
        envelope=EventEnvelope(
            event_id=event_id,
            event_type="erp.purchase-order.status-transition/v1",
            aggregate=subject,
            aggregate_version=version,
            occurred_at=NOW,
            published_at=NOW,
            payload_evidence_digest=digest({"event_id": event_id}),
        ),
    )


async def test_scheduled_tender_is_idempotent_and_uses_logical_time(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    subject = _subject("erp.tender/v1", "tender-1")

    def calendar_lookup(_reference: ResourceReference):
        def next_working_day(candidate: datetime.date) -> tuple[bool, datetime.date, str]:
            return False, candidate + datetime.timedelta(days=1), "calendar/v4"

        return next_working_day

    coordinator, _, _ = _coordinator(
        subject,
        {"dueDate": "2026-07-26", "status": "ACTIVE"},
        TENDER_DUE_DATE_BINDING,
        calendar_lookup=calendar_lookup,
    )
    async with sessions() as session:
        first = await coordinator.invoke_scheduled(
            session,
            invocation_id="schedule:tender-1:2026-07-18",
            release=TENDER_DUE_DATE_RELEASE,
            binding=TENDER_DUE_DATE_BINDING,
            subject=subject,
            logical_time=NOW,
        )
        await session.commit()
    async with sessions() as session:
        second = await coordinator.invoke_scheduled(
            session,
            invocation_id="schedule:tender-1:2026-07-18",
            release=TENDER_DUE_DATE_RELEASE,
            binding=TENDER_DUE_DATE_BINDING,
            subject=subject,
            logical_time=NOW,
        )
        await session.commit()

        occurrence = (await session.execute(select(RecipientOccurrenceRecord))).scalar_one()
        assert occurrence.fire_at_utc == datetime.datetime(2026, 7, 20, 3, 30)
        assert occurrence.materialization_payload["calendar_version"] == "calendar/v4"
        assert (await session.scalar(select(func.count(WorkOutboxRecord.id)))) == 0
        assert (await session.scalar(select(func.count(OutboxRecord.id)))) == 2
    assert first.reconciliation.created == 1
    assert second.reconciliation.unchanged == 1
    assert first.occurrence_ids == second.occurrence_ids


async def test_scheduled_loa_policy_expands_without_engine_branch(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    subject = _subject("erp.loa/v1", "loa-1")

    def calendar_lookup(_reference: ResourceReference):
        def working_day(candidate: datetime.date) -> tuple[bool, datetime.date, str]:
            return True, candidate, "calendar/v4"

        return working_day

    coordinator, _, _ = _coordinator(
        subject,
        {"warrantyEndDate": "2026-12-31", "status": "ACTIVE"},
        LOA_WARRANTY_EXPIRY_BINDING,
        calendar_lookup=calendar_lookup,
    )
    async with sessions() as session:
        outcome = await coordinator.invoke_scheduled(
            session,
            invocation_id="schedule:loa-1:warranty",
            release=LOA_WARRANTY_EXPIRY_RELEASE,
            binding=LOA_WARRANTY_EXPIRY_BINDING,
            subject=subject,
            logical_time=NOW,
        )
        await session.commit()
    assert outcome.reconciliation.created == 1
    async with sessions() as session:
        occurrence = (await session.execute(select(RecipientOccurrenceRecord))).scalar_one()
        assert occurrence.schedule_payload["anchor_field"] == "warrantyEndDate"
        assert occurrence.schedule_payload["offset_days"] == 30


async def test_po_event_gap_recovery_deduplication_and_stale_fence(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    subject = _subject("erp.purchase-order/v1", "po-1")
    coordinator, _, _ = _coordinator(
        subject,
        {"approvalRequestedAt": "2026-07-18", "status": "PENDING_APPROVAL"},
        source_version=3,
    )
    intake = AutomationEventIntake(sessions, coordinator)
    delivery = _delivery(subject, 3, "po-event-3")

    assert (
        await intake.consume(
            delivery,
            release=PO_APPROVAL_PENDING_RELEASE,
            binding=PO_APPROVAL_PENDING_BINDING,
            logical_time=NOW,
        )
    ).status == "gapped"
    async with sessions() as session:
        assert (await session.scalar(select(func.count(Reminder.id)))) == 0
        gap = (await session.execute(select(EventInboxRecord))).scalar_one()
        assert (gap.gap_from_version, gap.gap_to_version) == (1, 2)

    recovered = await intake.recover_gap(
        "po-event-3",
        release=PO_APPROVAL_PENDING_RELEASE,
        binding=PO_APPROVAL_PENDING_BINDING,
        logical_time=NOW,
    )
    assert recovered.status == "recovered"
    assert (
        await intake.consume(
            delivery,
            release=PO_APPROVAL_PENDING_RELEASE,
            binding=PO_APPROVAL_PENDING_BINDING,
            logical_time=NOW,
        )
    ).status == "duplicate"
    assert (
        await intake.consume(
            _delivery(subject, 2, "po-event-2"),
            release=PO_APPROVAL_PENDING_RELEASE,
            binding=PO_APPROVAL_PENDING_BINDING,
            logical_time=NOW,
        )
    ).status == "stale"
    async with sessions() as session:
        assert (await session.scalar(select(func.count(Reminder.id)))) == 1
        assert (await session.scalar(select(func.count(RecipientOccurrenceRecord.id)))) == 1


async def test_lifecycle_event_backlog_stages_one_workflow_start(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    subject = _subject("erp.tender/v1", "tender-events")
    coordinator, _, store = _coordinator(
        subject,
        {"dueDate": "2026-07-27", "status": "ACTIVE"},
        TENDER_DUE_DATE_BINDING,
    )
    async with sessions() as session:
        await coordinator.invoke_scheduled(
            session,
            invocation_id="schedule:tender-events",
            release=TENDER_DUE_DATE_RELEASE,
            binding=TENDER_DUE_DATE_BINDING,
            subject=subject,
            logical_time=NOW,
        )
        await session.commit()

    backbone = FakeEventBackbone(delivery_copies=2)
    publisher = LifecycleEventPublisher(sessions, backbone)
    assert await publisher.drain_once(logical_time=NOW) == 1
    adapter_intake = OrchestrationLifecycleIntake(sessions, store)
    outcomes = [
        await adapter_intake.consume(delivery, logical_time=NOW)
        async for delivery in backbone.deliveries()
    ]
    assert outcomes == ["applied", "duplicate"]
    async with sessions() as session:
        work = (await session.execute(select(WorkOutboxRecord))).scalar_one()
        assert work.command_type == "start"
        assert work.status == "pending"
