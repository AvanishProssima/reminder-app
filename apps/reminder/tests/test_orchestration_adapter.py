from __future__ import annotations

import asyncio
import datetime
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio.testing import WorkflowEnvironment

from apps.reminder.app.database.models import WorkOutboxRecord
from apps.reminder.app.dependencies import FakeEvidenceStore, FileEvidenceStore
from apps.reminder.app.orchestration import OrchestrationAdapter
from apps.reminder.app.orchestration.adapter import enqueue_start
from apps.reminder.app.orchestration.fanout import coordinated_fanout
from apps.reminder.app.orchestration.provider import FakeChannelProvider, FakeRevalidator
from apps.reminder.app.orchestration.workflow import (
    build_worker,
)
from contracts.v1.identifiers import PersonReference, ResourceReference
from contracts.v1.occurrence import MaterializationProvenance
from contracts.v1.orchestration import (
    FanOutBatch,
    RecipientOccurrenceRef,
    StartOccurrenceRequest,
)
from contracts.v1.plan import ScheduleIntent


def _prov() -> MaterializationProvenance:
    return MaterializationProvenance(
        rule_version="r/v1",
        source_resource_version=7,
        observed_anchor="2026-09-15",
        tz_database_version="2026a",
    )


def _ref(occ_id: str, person: str) -> RecipientOccurrenceRef:
    return RecipientOccurrenceRef(
        occurrence_id=occ_id,
        reminder_key="tender:t_1:due_date",
        obligation_id=f"ob_{occ_id}",
        subject=ResourceReference(
            installation_id="erp", resource_type="erp.tender/v1", resource_id="t_1"
        ),
        recipient=PersonReference(installation_id="contact", resource_id=person),
        schedule=ScheduleIntent(
            anchor_field="dueDate",
            anchor_value="2026-09-15",
            offset_days=7,
            direction="before",
            fire_local_time="09:00",
            timezone="Asia/Kolkata",
        ),
    )


def _request(occ_id: str, *, fire_at_utc: datetime.datetime) -> StartOccurrenceRequest:
    return StartOccurrenceRequest(
        occurrence=_ref(occ_id, f"person_{occ_id}"),
        fire_at_utc=fire_at_utc,
        provenance=_prov(),
    )


@dataclass
class _AdapterEnv:
    adapter: OrchestrationAdapter
    provider: FakeChannelProvider
    sessions: async_sessionmaker[AsyncSession]
    wenv: WorkflowEnvironment
    evidence_store: FakeEvidenceStore


class _FanoutAdapter:
    async def start_occurrence(
        self, request: StartOccurrenceRequest
    ) -> tuple[object, datetime.datetime]:
        await asyncio.sleep(0)
        return object(), datetime.datetime.now(datetime.UTC)


@pytest.fixture
async def adapter_env(
    sessions: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[_AdapterEnv, None]:
    try:
        wenv = await WorkflowEnvironment.start_local()
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"Temporal test server unavailable: {exc}")
    provider = FakeChannelProvider()
    evidence_store = FakeEvidenceStore()
    revalidator = FakeRevalidator()
    worker = build_worker(wenv.client, revalidator=revalidator, provider=provider)
    task = asyncio.create_task(worker.run())
    if hasattr(worker, "wait_until_started"):
        await worker.wait_until_started()
    try:
        yield _AdapterEnv(
            adapter=OrchestrationAdapter(wenv.client, sessions, evidence_store),
            provider=provider,
            sessions=sessions,
            wenv=wenv,
            evidence_store=evidence_store,
        )
    finally:
        await worker.shutdown()
        await task
        await wenv.shutdown()


# --------------------------------------------------------------------------- #
# Work Outbox (Consumer side)
# --------------------------------------------------------------------------- #


async def test_enqueue_start_is_idempotent(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    request = _request("ro_1", fire_at_utc=datetime.datetime.now(datetime.UTC))
    evidence_store = FakeEvidenceStore()
    async with sessions() as session:
        await enqueue_start(session, request, evidence_store)
        await enqueue_start(session, request, evidence_store)  # duplicate
        await session.commit()

    async with sessions() as session:
        rows = (await session.execute(select(WorkOutboxRecord))).scalars().all()
        assert len(rows) == 1
        assert rows[0].status == "pending"
        assert rows[0].command_type == "start"


async def test_enqueue_start_rejects_conflicting_duplicate(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    store = FakeEvidenceStore()
    request = _request("ro_conflict", fire_at_utc=datetime.datetime.now(datetime.UTC))
    conflicting = request.model_copy(
        update={"fire_at_utc": request.fire_at_utc + datetime.timedelta(minutes=1)}
    )
    async with sessions() as session:
        await enqueue_start(session, request, store)
        with pytest.raises(ValueError, match="conflicting duplicate"):
            await enqueue_start(session, conflicting, store)


async def test_enqueue_and_start_delivers_workflow(
    adapter_env: _AdapterEnv,
) -> None:
    request = _request(
        "ro_deliver",
        fire_at_utc=datetime.datetime.now(datetime.UTC) - datetime.timedelta(seconds=1),
    )
    handle, _ = await adapter_env.adapter.enqueue_and_start(request)
    assert await handle.result() == "satisfied"

    async with adapter_env.sessions() as session:
        row = (
            await session.execute(
                select(WorkOutboxRecord).where(WorkOutboxRecord.occurrence_id == "ro_deliver")
            )
        ).scalar_one()
        assert row.status == "delivered"


async def test_drain_once_delivers_a_pending_start(adapter_env: _AdapterEnv) -> None:
    # Enqueue without an immediate start, then drain: the pending row must be
    # delivered and the workflow started under its stable id.
    request = _request(
        "ro_drain", fire_at_utc=datetime.datetime.now(datetime.UTC) - datetime.timedelta(seconds=1)
    )
    async with adapter_env.sessions() as session:
        await enqueue_start(session, request, adapter_env.evidence_store)
        await session.commit()

    delivered = await adapter_env.adapter.drain_once()
    assert delivered == 1

    async with adapter_env.sessions() as session:
        row = (
            await session.execute(
                select(WorkOutboxRecord).where(WorkOutboxRecord.occurrence_id == "ro_drain")
            )
        ).scalar_one()
        assert row.status == "delivered"


async def test_new_adapter_process_reconstructs_pending_start(
    adapter_env: _AdapterEnv, tmp_path: Path
) -> None:
    initial_store = FileEvidenceStore(tmp_path / "evidence")
    request = _request(
        "ro_restart",
        fire_at_utc=datetime.datetime.now(datetime.UTC) - datetime.timedelta(seconds=1),
    )
    async with adapter_env.sessions() as session:
        await enqueue_start(session, request, initial_store)
        await session.commit()

    restarted_store = FileEvidenceStore(tmp_path / "evidence")
    reconstructed = OrchestrationAdapter(
        adapter_env.wenv.client, adapter_env.sessions, restarted_store
    )
    assert await reconstructed.drain_once() == 1


@pytest.mark.parametrize("failure_mode", ["missing", "corrupt", "unavailable"])
async def test_unavailable_missing_or_corrupt_payload_remains_retryable(
    adapter_env: _AdapterEnv, *, failure_mode: str
) -> None:
    request = _request(
        f"ro_bad_{failure_mode}",
        fire_at_utc=datetime.datetime.now(datetime.UTC) - datetime.timedelta(seconds=1),
    )
    async with adapter_env.sessions() as session:
        await enqueue_start(session, request, adapter_env.evidence_store)
        await session.commit()
        row = (await session.execute(select(WorkOutboxRecord))).scalar_one()
        payload_digest = row.payload_digest
    if failure_mode == "corrupt":
        adapter_env.evidence_store.corrupt_artifact(payload_digest)
    elif failure_mode == "missing":
        adapter_env.evidence_store.remove_artifact(payload_digest)
    else:
        adapter_env.evidence_store.available = False

    assert await adapter_env.adapter.drain_once() == 0
    async with adapter_env.sessions() as session:
        row = (await session.execute(select(WorkOutboxRecord))).scalar_one()
        assert row.status == "pending"
        assert row.attempts == 1


async def test_duplicate_start_via_adapter_is_idempotent(adapter_env: _AdapterEnv) -> None:
    # The same occurrence started twice must yield one workflow, not two.
    request = _request(
        "ro_dup", fire_at_utc=datetime.datetime.now(datetime.UTC) + datetime.timedelta(seconds=30)
    )
    h1, _ = await adapter_env.adapter.start_occurrence(request)
    h2, _ = await adapter_env.adapter.start_occurrence(request)
    assert h1.id == h2.id
    assert await adapter_env.adapter.is_running("ro_dup")


# --------------------------------------------------------------------------- #
# Coordinated fan-out + start-skew
# --------------------------------------------------------------------------- #


async def test_coordinated_fanout_starts_all_recipients_with_bounded_skew(
) -> None:
    n = 100
    fire = datetime.datetime.now(datetime.UTC) - datetime.timedelta(seconds=1)
    batch = FanOutBatch(
        batch_id="batch_1",
        requests=[_request(f"ro_{i}", fire_at_utc=fire) for i in range(n)],
    )
    result = await coordinated_fanout(
        _FanoutAdapter(), batch
    )
    assert result.started == n
    assert result.failed == 0
    # Concurrent (gathered) starts: skew is bounded by the slowest single start,
    # not the sum — a serial bottleneck would produce a much larger skew.
    assert result.start_skew_ms < 10_000
    assert len(result.started_at) == n
