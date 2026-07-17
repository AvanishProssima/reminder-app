from __future__ import annotations

import asyncio
import datetime
from pathlib import Path

from pydantic import JsonValue
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from temporalio.testing import WorkflowEnvironment

from apps.reminder.app import acknowledgement
from apps.reminder.app.automation import AutomationCoordinator, audience_selector_digest
from apps.reminder.app.catalog import (
    PO_APPROVAL_PENDING_BINDING,
    PO_APPROVAL_PENDING_RELEASE,
    TENDER_DUE_DATE_BINDING,
    TENDER_DUE_DATE_RELEASE,
)
from apps.reminder.app.database import Base
from apps.reminder.app.database.models import AcknowledgementNonce, RecipientOccurrenceRecord
from apps.reminder.app.dependencies import (
    EvidenceAssembler,
    FakeContact,
    FakeERP,
    FakeEventBackbone,
    FakeEvidenceStore,
)
from apps.reminder.app.event_intake import AutomationEventIntake
from apps.reminder.app.lifecycle_events import LifecycleEventPublisher, OrchestrationLifecycleIntake
from apps.reminder.app.orchestration import OrchestrationAdapter, SqlWorkflowProjector
from apps.reminder.app.orchestration.fanout import coordinated_fanout
from apps.reminder.app.orchestration.provider import FakeChannelProvider, FakeRevalidator
from apps.reminder.app.orchestration.workflow import build_worker
from contracts.v1.acknowledgement import (
    AcknowledgementIdentityProof,
    ExplicitAcknowledgementAction,
)
from contracts.v1.canonical import digest
from contracts.v1.dependencies import ERPProjectionEvidence, EventDelivery, EventEnvelope
from contracts.v1.identifiers import PersonReference, ResourceReference
from contracts.v1.occurrence import MaterializationProvenance
from contracts.v1.orchestration import (
    FanOutBatch,
    RecipientOccurrenceRef,
    StartOccurrenceRequest,
)
from contracts.v1.plan import ScheduleIntent
from contracts.v1.release import AutomationBinding

NOW = datetime.datetime(2026, 7, 18, 9, 0, tzinfo=datetime.UTC)
PERSON = PersonReference(installation_id="contact", resource_id="person-1")


def _coordinator(
    subject: ResourceReference,
    fields: dict[str, JsonValue],
    binding: AutomationBinding,
) -> tuple[AutomationCoordinator, FakeEvidenceStore]:
    erp = FakeERP()
    erp.add_authoritative_projection(
        ERPProjectionEvidence(
            subject=subject,
            source_version=1,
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

    def calendar_lookup(_reference: ResourceReference):
        def working_day(candidate: datetime.date) -> tuple[bool, datetime.date, str]:
            return True, candidate, "calendar/certification-v1"

        return working_day

    return (
        AutomationCoordinator(
            erp,
            contact,
            EvidenceAssembler(store),
            calendar_lookup=calendar_lookup,
        ),
        store,
    )


async def _wait_for_state(
    sessions: async_sessionmaker[AsyncSession], occurrence_id: str, state: str
) -> None:
    observed = "missing"
    for _ in range(200):
        async with sessions() as session:
            row = (
                await session.execute(
                    select(RecipientOccurrenceRecord).where(
                        RecipientOccurrenceRecord.occurrence_id == occurrence_id
                    )
                )
            ).scalar_one()
            observed = row.state
            if row.state == state:
                return
        await asyncio.sleep(0.01)
    raise AssertionError(f"occurrence did not reach {state} (last state: {observed})")


async def _certify_cycle(
    sessions: async_sessionmaker[AsyncSession],
    environment: WorkflowEnvironment,
    *,
    project: str,
    cycle: int,
) -> None:
    if project == "po":
        release = PO_APPROVAL_PENDING_RELEASE
        binding = PO_APPROVAL_PENDING_BINDING
        subject = ResourceReference(
            installation_id="erp",
            resource_type="erp.purchase-order/v1",
            resource_id=f"po-cert-{cycle}",
        )
        fields: dict[str, JsonValue] = {
            "approvalRequestedAt": "2026-07-16",
            "status": "PENDING_APPROVAL",
        }
    else:
        release = TENDER_DUE_DATE_RELEASE
        binding = TENDER_DUE_DATE_BINDING
        subject = ResourceReference(
            installation_id="erp",
            resource_type="erp.tender/v1",
            resource_id=f"tender-cert-{cycle}",
        )
        fields = {"dueDate": "2026-07-24", "status": "ACTIVE"}
    coordinator, store = _coordinator(subject, fields, binding)

    if project == "po":
        intake = AutomationEventIntake(sessions, coordinator)
        event_id = f"po-cert-event-{cycle}"
        event_outcome = await intake.consume(
            EventDelivery(
                delivery_id=f"delivery:{event_id}",
                delivery_attempt=1,
                envelope=EventEnvelope(
                    event_id=event_id,
                    event_type="erp.purchase-order.status-transition/v1",
                    aggregate=subject,
                    aggregate_version=1,
                    occurred_at=NOW,
                    published_at=NOW,
                    payload_evidence_digest=digest({"event_id": event_id}),
                ),
            ),
            release=release,
            binding=binding,
            logical_time=NOW,
        )
        assert event_outcome.status == "applied"
    else:
        async with sessions() as session:
            automation_outcome = await coordinator.invoke_scheduled(
                session,
                invocation_id=f"tender-cert-schedule-{cycle}",
                release=release,
                binding=binding,
                subject=subject,
                logical_time=NOW,
            )
            await session.commit()
        assert automation_outcome.reconciliation.created == 1

    async with sessions() as session:
        occurrence = (
            await session.execute(
                select(RecipientOccurrenceRecord).where(
                    RecipientOccurrenceRecord.state == "scheduled"
                ).order_by(RecipientOccurrenceRecord.created_at.desc())
            )
        ).scalars().first()
        assert occurrence is not None
        occurrence_id = occurrence.occurrence_id

    backbone = FakeEventBackbone()
    assert await LifecycleEventPublisher(sessions, backbone).drain_once(logical_time=NOW) >= 1
    lifecycle = OrchestrationLifecycleIntake(sessions, store)
    async for delivery in backbone.deliveries():
        await lifecycle.consume(delivery, logical_time=NOW)

    adapter = OrchestrationAdapter(environment.client, sessions, store)
    assert await adapter.drain_once() >= 1
    await _wait_for_state(sessions, occurrence_id, "provider_accepted")

    async with sessions() as session:
        nonce = (
            await session.execute(
                select(AcknowledgementNonce).where(
                    AcknowledgementNonce.occurrence_id == occurrence_id
                )
            )
        ).scalar_one()
        result = await acknowledgement.acknowledge(
            session,
            ExplicitAcknowledgementAction(
                occurrence_id=occurrence_id,
                nonce=nonce.nonce,
                action_digest=nonce.action_digest,
                expires_at=nonce.expires_at,
            ),
            AcknowledgementIdentityProof(
                person=PERSON,
                proof_digest=f"sha256:{project}-proof-{cycle}",
            ),
            now=NOW,
            evidence_store=store,
        )
        await session.commit()
    assert result.status == "acknowledged"
    assert await adapter.drain_once() >= 1
    handle = environment.client.get_workflow_handle(
        f"reminder.recipient-occurrence:{occurrence_id}"
    )
    assert await handle.result() == "satisfied"
    await _wait_for_state(sessions, occurrence_id, "satisfied")


async def test_two_po_and_two_tender_cycles_reach_satisfied(
    tmp_path: Path,
) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'certification.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    environment = await WorkflowEnvironment.start_local()
    worker = build_worker(
        environment.client,
        revalidator=FakeRevalidator(),
        provider=FakeChannelProvider(),
        projector=SqlWorkflowProjector(sessions),
    )
    task = asyncio.create_task(worker.run())
    if hasattr(worker, "wait_until_started"):
        await worker.wait_until_started()
    try:
        for project in ("po", "tender"):
            for cycle in (1, 2):
                await _certify_cycle(sessions, environment, project=project, cycle=cycle)
    finally:
        await worker.shutdown()
        await task
        await environment.shutdown()
        await engine.dispose()


async def test_real_temporal_100_recipient_start_skew_meets_objectives(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    environment = await WorkflowEnvironment.start_local()
    try:
        fire_at = datetime.datetime.now(datetime.UTC) - datetime.timedelta(seconds=1)
        requests = []
        for index in range(100):
            occurrence_id = f"fanout-cert-{index}"
            requests.append(
                StartOccurrenceRequest(
                    occurrence=RecipientOccurrenceRef(
                        occurrence_id=occurrence_id,
                        reminder_key=f"fanout:{index}",
                        obligation_id=f"obligation:{index}",
                        subject=ResourceReference(
                            installation_id="erp",
                            resource_type="erp.tender/v1",
                            resource_id="tender-fanout",
                        ),
                        recipient=PersonReference(
                            installation_id="contact", resource_id=f"person-{index}"
                        ),
                        schedule=ScheduleIntent(
                            anchor_field="dueDate",
                            anchor_value="2026-07-18",
                            offset_days=0,
                            direction="before",
                            fire_local_time="09:00",
                            timezone="UTC",
                        ),
                    ),
                    fire_at_utc=fire_at,
                    provenance=MaterializationProvenance(
                        rule_version="certification/v1",
                        source_resource_version=1,
                        observed_anchor="2026-07-18",
                        tz_database_version="2026a",
                    ),
                )
            )
        adapter = OrchestrationAdapter(environment.client, sessions, FakeEvidenceStore())
        result = await coordinated_fanout(
            adapter, FanOutBatch(batch_id="certification-100", requests=requests)
        )
        assert result.started == 100 and result.failed == 0
        ordered = sorted(result.started_at)
        offsets = [(value - ordered[0]).total_seconds() for value in ordered]
        assert offsets[94] <= 5
        assert offsets[98] <= 15
        await asyncio.gather(
            *(
                environment.client.get_workflow_handle(
                    f"reminder.recipient-occurrence:fanout-cert-{index}"
                ).terminate(reason="start-skew certification complete")
                for index in range(100)
            )
        )
    finally:
        await environment.shutdown()
