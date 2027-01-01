from __future__ import annotations

import asyncio
import datetime
from collections.abc import AsyncGenerator
from dataclasses import dataclass

import pytest
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer

from apps.reminder.app.orchestration.adapter import to_workflow_input
from apps.reminder.app.orchestration.provider import (
    FakeChannelProvider,
    FakeRevalidator,
)
from apps.reminder.app.orchestration.workflow import (
    TASK_QUEUE,
    ChannelEventSignal,
    RecipientOccurrenceWorkflow,
    build_worker,
)
from contracts.v1.identifiers import PersonReference, ResourceReference
from contracts.v1.occurrence import MaterializationProvenance
from contracts.v1.orchestration import (
    RecipientOccurrenceRef,
    StartOccurrenceRequest,
    workflow_id_for,
)
from contracts.v1.plan import ScheduleIntent


@dataclass
class _Env:
    client: object
    provider: FakeChannelProvider
    revalidator: FakeRevalidator
    env: WorkflowEnvironment


def _prov() -> MaterializationProvenance:
    return MaterializationProvenance(
        rule_version="r/v1",
        source_resource_version=7,
        observed_anchor="2026-09-15",
        tz_database_version="2026a",
    )


def _ref(occ_id: str = "ro_1", person: str = "person_a") -> RecipientOccurrenceRef:
    return RecipientOccurrenceRef(
        occurrence_id=occ_id,
        reminder_key="tender:t_1:due_date",
        obligation_id="ob_1",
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


def _request(
    occ_id: str = "ro_1",
    *,
    fire_at_utc: datetime.datetime,
    criterion: str = "provider_accepted",
    deadline_utc: datetime.datetime | None = None,
) -> StartOccurrenceRequest:
    return StartOccurrenceRequest(
        occurrence=_ref(occ_id),
        fire_at_utc=fire_at_utc,
        provenance=_prov(),
        completion_criterion=criterion,
        deadline_utc=deadline_utc,
    )


@pytest.fixture
async def env() -> AsyncGenerator[_Env, None]:
    try:
        wenv = await WorkflowEnvironment.start_local()
    except Exception as exc:  # pragma: no cover - skip when no Temporal server present
        pytest.skip(f"Temporal test server unavailable: {exc}")
    provider = FakeChannelProvider()
    revalidator = FakeRevalidator()
    worker = build_worker(
        wenv.client, revalidator=revalidator, provider=provider, task_queue=TASK_QUEUE
    )
    run_task = asyncio.create_task(worker.run())
    try:
        if hasattr(worker, "wait_until_started"):
            await worker.wait_until_started()
        yield _Env(client=wenv.client, provider=provider, revalidator=revalidator, env=wenv)
    finally:
        await worker.shutdown()
        await run_task
        await wenv.shutdown()


async def _start(env: _Env, request: StartOccurrenceRequest) -> object:
    return await env.client.start_workflow(  # type: ignore[attr-defined]
        RecipientOccurrenceWorkflow.run,
        to_workflow_input(request),
        id=workflow_id_for(request.occurrence.occurrence_id),
        task_queue=TASK_QUEUE,
    )


async def _wait_state(handle: object, target: str, timeout: float = 10.0) -> None:
    """Poll the ``current_state`` query until it reaches ``target``."""
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        try:
            state = await handle.query(RecipientOccurrenceWorkflow.current_state)  # type: ignore[attr-defined]
        except Exception:
            state = ""
        if state == target:
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"never reached state {target!r}")


# --------------------------------------------------------------------------- #
# Happy path + lifecycle
# --------------------------------------------------------------------------- #


async def test_workflow_happy_path_reaches_satisfied(env: _Env) -> None:
    fire = datetime.datetime.now(datetime.UTC) - datetime.timedelta(seconds=1)
    handle = await _start(env, _request(fire_at_utc=fire))
    result = await handle.result()  # type: ignore[attr-defined]
    assert result == "satisfied"
    assert len(env.provider.send_receipts) == 1


async def test_revalidation_suppression_reaches_suppressed(env: _Env) -> None:
    env.revalidator.reject("t_1")
    fire = datetime.datetime.now(datetime.UTC) - datetime.timedelta(seconds=1)
    handle = await _start(env, _request("ro_sup", fire_at_utc=fire))
    result = await handle.result()  # type: ignore[attr-defined]
    assert result == "suppressed"
    assert env.provider.send_receipts == {}  # never crossed the boundary


# --------------------------------------------------------------------------- #
# Effect Boundary + crash safety (the heart of M6)
# --------------------------------------------------------------------------- #


async def test_crash_after_boundary_retries_idempotently_and_satisfies(env: _Env) -> None:
    # Two transient send failures, then success — the boundary was already crossed
    # before the first attempt, so retries replay the SAME invocation_id and the
    # provider records exactly one receipt (no duplicate effect).
    env.provider.fail_next_sends(2)
    fire = datetime.datetime.now(datetime.UTC) - datetime.timedelta(seconds=1)
    handle = await _start(env, _request("ro_crash_post", fire_at_utc=fire))
    result = await handle.result()  # type: ignore[attr-defined]
    assert result == "satisfied"
    assert len(env.provider.send_receipts) == 1
    assert len(env.provider.send_attempts) == 3  # failed, failed, succeeded


async def test_crash_before_boundary_still_cancellable(env: _Env) -> None:
    # A far-future fire leaves the occurrence pre-boundary; a cancel signal lands
    # during the wait and must take effect (reschedule/cancel are pre-boundary only).
    fire = datetime.datetime.now(datetime.UTC) + datetime.timedelta(seconds=30)
    handle = await _start(env, _request("ro_cancel", fire_at_utc=fire))
    await _wait_state(handle, "scheduled")
    await handle.signal(RecipientOccurrenceWorkflow.cancel)  # type: ignore[attr-defined]
    result = await handle.result()  # type: ignore[attr-defined]
    assert result == "cancelled"
    assert env.provider.send_receipts == {}  # never crossed the boundary


async def test_provider_timeout_becomes_indeterminate_then_reconciled(env: _Env) -> None:
    # Send always fails -> indeterminate -> reconcile resolves to delivered.
    env.provider.always_timeout(True)
    env.provider.set_reconciled_outcome("delivered")
    fire = datetime.datetime.now(datetime.UTC) - datetime.timedelta(seconds=1)
    handle = await _start(env, _request("ro_timeout", fire_at_utc=fire))
    result = await handle.result()  # type: ignore[attr-defined]
    assert result == "satisfied"


# --------------------------------------------------------------------------- #
# Duplicate events
# --------------------------------------------------------------------------- #


async def test_duplicate_channel_events_are_idempotent(env: _Env) -> None:
    fire = datetime.datetime.now(datetime.UTC) - datetime.timedelta(seconds=1)
    handle = await _start(env, _request("ro_dupe", fire_at_utc=fire, criterion="read"))
    await _wait_state(handle, "provider_accepted")

    now = datetime.datetime.now(datetime.UTC).isoformat()
    # "delivered" twice is an idempotent no-op (same-rank duplicate), then "read".
    await handle.signal(  # type: ignore[attr-defined]
        RecipientOccurrenceWorkflow.channel_event, ChannelEventSignal("delivered", now)
    )
    await handle.signal(  # type: ignore[attr-defined]
        RecipientOccurrenceWorkflow.channel_event, ChannelEventSignal("delivered", now)
    )
    await handle.signal(  # type: ignore[attr-defined]
        RecipientOccurrenceWorkflow.channel_event, ChannelEventSignal("read", now)
    )
    result = await handle.result()  # type: ignore[attr-defined]
    assert result == "satisfied"


async def test_duplicate_start_is_idempotent_under_stable_id(env: _Env) -> None:
    fire = datetime.datetime.now(datetime.UTC) + datetime.timedelta(seconds=30)
    handle = await _start(env, _request("ro_dupstart", fire_at_utc=fire))
    await _wait_state(handle, "scheduled")
    # A second start under the same stable workflow id must not create a second run.
    with pytest.raises(WorkflowAlreadyStartedError):
        await _start(env, _request("ro_dupstart", fire_at_utc=fire))
    await handle.signal(RecipientOccurrenceWorkflow.cancel)  # type: ignore[attr-defined]
    assert await handle.result() == "cancelled"  # type: ignore[attr-defined]


# --------------------------------------------------------------------------- #
# Replay determinism
# --------------------------------------------------------------------------- #


async def test_completed_workflow_replays_cleanly(env: _Env) -> None:
    fire = datetime.datetime.now(datetime.UTC) - datetime.timedelta(seconds=1)
    handle = await _start(env, _request("ro_replay", fire_at_utc=fire))
    assert await handle.result() == "satisfied"  # type: ignore[attr-defined]
    history = await handle.fetch_history()  # type: ignore[attr-defined]
    # Replaying the recorded history through a fresh replayer must not raise a
    # nondeterminism error — this is the guarantee Temporal gives on every replay.
    replayer = Replayer(workflows=[RecipientOccurrenceWorkflow])
    result = await replayer.replay_workflow(history)
    assert result.replay_failure is None
