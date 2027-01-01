"""Drive the Recipient Occurrence workflow on the real Temporal test server.

These are the chaos tests the M6 exit gate asks for: a lost send response, provider
rejection, reschedule and cancellation fences, stale signals, escalation after the
acknowledgement window, and a 100-recipient fan-out.

How the time-skipping server behaves shapes every helper here: the clock only moves
when a test asks it to, a single skip can jump a workflow through several stages at
once, and a workflow woken by a signal needs one more nudge before its result is
collectable. So tests skip to just past the fire instant, act while the occurrence waits
in its acknowledgement window, then settle the clock to collect the outcome.
"""

from __future__ import annotations

import asyncio
import datetime
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from temporalio.client import Client, WorkflowHandle
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from apps.reminder.app.database import Base
from apps.reminder.app.database import models as M
from apps.reminder.app.occurrence import workflow_id_for
from apps.reminder.app.workflows import RecipientOccurrenceWorkflow
from apps.reminder.app.workflows.activities import (
    ALL_ACTIVITIES,
    ActivityContext,
    set_activity_context,
)
from apps.reminder.test_support import FakeErp, FakeWhatsApp
from apps.reminder.test_support.fake_whatsapp import ProviderRejected
from apps.reminder.tests.scenarios import BOTH, JAVED, apply_plan, tender, tender_release
from contracts.v1.delivery import ProviderOutcome, RevalidatedSubject
from contracts.v1.identifiers import PersonReference, ResourceReference
from contracts.v1.workflow import (
    AcknowledgeSignal,
    CancelSignal,
    ChannelOutcomeSignal,
    OccurrenceInput,
    OccurrenceStatus,
    RescheduleSignal,
)

WINDOW_SECONDS = 48 * 3600
TASK_QUEUE = "recipient-occurrence-test"
NOW = datetime.datetime.now(datetime.UTC)
TICK = datetime.timedelta(seconds=1)
#: The fire instant must lie in the server's future for "before the fire" scenarios to
#: be reachable at all, so the subject's due date is computed from today rather than
#: pinned. 7 days before the due date at 09:00 IST is the fire instant; 30 days out
#: keeps every time skip small enough for the test server.
DUE = (datetime.date.today() + datetime.timedelta(days=30)).isoformat()

TENDER_A = ResourceReference(
    installation_id="erp", resource_type="erp.tender/v1", resource_id="tender_A"
)


def _aware(value: datetime.datetime | None) -> datetime.datetime:
    assert value is not None
    return value if value.tzinfo else value.replace(tzinfo=datetime.UTC)


def _live_tender(status: str, *, due=DUE, version=7) -> RevalidatedSubject:
    return RevalidatedSubject(
        subject=TENDER_A, source_version=version, fields={"dueDate": due, "status": status}
    )


@dataclass
class Harness:
    """A running worker bound to an in-memory database and the contract fakes."""

    client: Client
    env: WorkflowEnvironment
    sessions: async_sessionmaker[AsyncSession]
    whatsapp: FakeWhatsApp
    erp: FakeErp
    handles: dict[str, WorkflowHandle] = field(default_factory=dict)

    async def start(self, occurrence: M.Occurrence) -> WorkflowHandle:
        handle = await self.client.start_workflow(
            RecipientOccurrenceWorkflow.run,
            OccurrenceInput(
                occurrence_id=occurrence.id,
                fire_at_utc=_aware(occurrence.fire_at_utc),
                schedule_version=occurrence.schedule_version,
                acknowledgement_window_seconds=WINDOW_SECONDS,
            ),
            id=workflow_id_for(occurrence.id),
            task_queue=TASK_QUEUE,
        )
        self.handles[occurrence.id] = handle
        return handle

    async def status(self, occurrence_id: str) -> OccurrenceStatus:
        return await self.handles[occurrence_id].query(RecipientOccurrenceWorkflow.status)

    async def signal(self, occurrence_id: str, handler, signal) -> None:
        await self.handles[occurrence_id].signal(handler, signal)

    async def stored(self, occurrence_id: str) -> M.Occurrence:
        async with self.sessions() as session:
            row = await session.get(M.Occurrence, occurrence_id)
        assert row is not None
        return row

    async def state_of(self, occurrence_id: str) -> str:
        return (await self.stored(occurrence_id)).state

    async def count_in_state(self, state: str) -> int:
        async with self.sessions() as session:
            return int(
                (
                    await session.execute(
                        select(func.count())
                        .select_from(M.Occurrence)
                        .where(M.Occurrence.state == state)
                    )
                ).scalar_one()
            )

    async def escalations_of(self, occurrence_id: str) -> list[M.Occurrence]:
        async with self.sessions() as session:
            rows = (await session.execute(select(M.Occurrence))).scalars()
            return [r for r in rows if r.escalated_from == occurrence_id]

    # -- waiting helpers, written against the time-skipping clock -------------

    async def fire(self, occurrence_id: str, fire_at: datetime.datetime | None = None) -> None:
        """Advance to just past the fire instant and wait for the message to release.

        Stops right after the send: the occurrence is then waiting in its window, so a
        test can acknowledge, cancel, or expire it. ``fire_at`` overrides the stored
        instant for a workflow that was rescheduled after it started.
        """
        fire = fire_at or _aware((await self.stored(occurrence_id)).fire_at_utc)
        await self.env.sleep(max(fire - await self.env.get_current_time(), TICK) + TICK)
        await self.until_released(occurrence_id)

    async def until_released(self, occurrence_id: str) -> None:
        await _until(lambda: _released(self, occurrence_id))

    async def fire_all(self, occurrence_ids: list[str]) -> None:
        """Advance once to a shared fire instant and wait for every message to release.

        Siblings scheduled from one subject fire together, so a single skip releases
        them all; skipping once per occurrence would re-enter an already-passed time.
        """
        fire = _aware((await self.stored(occurrence_ids[0])).fire_at_utc)
        await self.env.sleep(max(fire - await self.env.get_current_time(), TICK) + TICK)
        for occurrence_id in occurrence_ids:
            await self.until_released(occurrence_id)

    async def skip_to_fire(self, occurrence_id: str) -> None:
        """Skip to the fire instant for paths that never reach delivery_pending."""
        fire = _aware((await self.stored(occurrence_id)).fire_at_utc)
        await self.env.sleep(max(fire - await self.env.get_current_time(), TICK) + TICK)

    async def settle(self) -> None:
        """Let a woken workflow run on, then collect nothing; tests then read state."""
        await asyncio.sleep(0.2)
        await self.env.sleep(datetime.timedelta(seconds=2))

    async def expire_window(self) -> None:
        """Skip past the acknowledgement deadline so escalation is evaluated."""
        await self.env.sleep(datetime.timedelta(days=3))

    async def outcome(self, occurrence_id: str) -> str:
        return await asyncio.wait_for(self.handles[occurrence_id].result(), timeout=30)

    async def acknowledge(self, occurrence_id: str) -> None:
        await self.signal(
            occurrence_id,
            RecipientOccurrenceWorkflow.acknowledge,
            AcknowledgeSignal(acknowledged_at=NOW),
        )

    async def cancel(self, occurrence_id: str) -> None:
        await self.signal(
            occurrence_id,
            RecipientOccurrenceWorkflow.cancel_occurrence,
            CancelSignal(),
        )

    async def evidence(self, occurrence_id: str, *outcomes: ProviderOutcome) -> None:
        for outcome in outcomes:
            await self.signal(
                occurrence_id,
                RecipientOccurrenceWorkflow.channel_outcome,
                ChannelOutcomeSignal(outcome=outcome, event_id=f"evt_{outcome}"),
            )


async def _released(h: Harness, occurrence_id: str) -> bool:
    return await h.state_of(occurrence_id) in ("delivery_pending", "read", "delivered")


async def _until(pred: Callable[[], Awaitable[bool]], timeout=20.0) -> None:
    for _ in range(int(timeout / 0.05)):
        if await pred():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("condition not reached in time")


@pytest_asyncio.fixture
async def env():
    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=pydantic_data_converter
    ) as environment:
        yield environment


@pytest_asyncio.fixture
async def harness(env, tmp_path):
    # A file-backed sqlite database with a real pool: every concurrent activity gets
    # its own connection. A single shared connection would make one activity's commit
    # race another's in-flight statement under fan-out.
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'occurrences.db'}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.exec_driver_sql("PRAGMA journal_mode=WAL")
    sessions = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    whatsapp, erp = FakeWhatsApp(), FakeErp()
    set_activity_context(ActivityContext(sessions=sessions, delivery=whatsapp, source=erp))

    async with Worker(
        client=env.client,
        task_queue=TASK_QUEUE,
        workflows=[RecipientOccurrenceWorkflow],
        activities=ALL_ACTIVITIES,
    ):
        yield Harness(env.client, env, sessions, whatsapp, erp)
    set_activity_context(None)
    await engine.dispose()


async def _seed(harness: Harness, *, audience=(JAVED,), escalation=True) -> list[M.Occurrence]:
    """Register the policy and apply a plan. Workflows are not started yet."""
    release = tender_release(escalation=escalation)
    async with harness.sessions() as session:
        applied = await apply_plan(
            session, release, [tender("tender_A", due=DUE, audience=audience)]
        )
        await session.commit()
    harness.erp.put(_live_tender("ACTIVE"))
    return applied.occurrences


async def _start_all(harness: Harness, occurrences) -> None:
    for occurrence in occurrences:
        await harness.start(occurrence)


async def _seeded_and_started(harness: Harness, **seed) -> M.Occurrence:
    occurrence = (await _seed(harness, **seed))[0]
    await harness.start(occurrence)
    return occurrence


# -- the happy path ------------------------------------------------------------


async def test_delivery_then_acknowledgement_completes_the_occurrence(harness) -> None:
    occurrence = await _seeded_and_started(harness)

    await harness.fire(occurrence.id)
    assert len(harness.whatsapp.sends) == 1
    assert (await harness.stored(occurrence.id)).effect_boundary_at is not None

    await harness.acknowledge(occurrence.id)
    await harness.settle()

    assert await harness.outcome(occurrence.id) == "satisfied"
    assert await harness.state_of(occurrence.id) == "satisfied"


async def test_workflow_history_carries_references_not_content(harness) -> None:
    """Only references and digests travel through Temporal (ADR 0029/0099)."""
    occurrence = await _seeded_and_started(harness)
    await harness.fire(occurrence.id)
    await harness.acknowledge(occurrence.id)
    await harness.settle()
    await harness.outcome(occurrence.id)

    blob = str(await harness.handles[occurrence.id].fetch_history())
    assert occurrence.id in blob  # an opaque reference is all the workflow needs
    assert "tender_due_reminder" not in blob  # the template stays with WhatsApp
    assert "person_javed" not in blob  # so does the recipient's identity
    assert "phone" not in blob.lower()


# -- crash and replay safety ------------------------------------------------------


async def test_a_lost_send_response_is_resolved_from_the_effect_receipt(harness) -> None:
    """The effect is released but the caller never hears back (ADR 0049)."""
    harness.whatsapp.on_send(harness.whatsapp.release_without_response)
    occurrence = await _seeded_and_started(harness)

    await harness.fire(occurrence.id)
    await harness.acknowledge(occurrence.id)
    await harness.settle()

    assert await harness.outcome(occurrence.id) == "satisfied"
    assert len(harness.whatsapp.sends) == 1
    assert (await harness.stored(occurrence.id)).channel_message_ref is not None


async def test_a_provider_rejection_fails_the_occurrence(harness) -> None:
    async def reject(_request) -> None:
        raise ProviderRejected("template paused by provider")

    harness.whatsapp.on_send(reject)
    occurrence = await _seeded_and_started(harness)

    await harness.skip_to_fire(occurrence.id)

    assert await harness.outcome(occurrence.id) == "failed"
    assert harness.whatsapp.sends == []


# -- the Effect Boundary fence (ADR 0092) ------------------------------------------


async def test_cancelling_before_the_fire_time_sends_nothing(harness) -> None:
    occurrence = await _seeded_and_started(harness)

    await harness.cancel(occurrence.id)
    await harness.settle()

    assert await harness.outcome(occurrence.id) == "cancelled"
    assert harness.whatsapp.sends == []


async def test_cancelling_after_the_boundary_cannot_unsend(harness) -> None:
    occurrence = await _seeded_and_started(harness)
    await harness.fire(occurrence.id)

    await harness.cancel(occurrence.id)
    await harness.acknowledge(occurrence.id)
    await harness.settle()

    assert await harness.outcome(occurrence.id) == "satisfied"
    assert len(harness.whatsapp.sends) == 1


async def test_a_reschedule_before_the_fire_time_moves_the_send(harness) -> None:
    occurrence = await _seeded_and_started(harness)
    later = NOW + datetime.timedelta(days=60)

    await harness.signal(
        occurrence.id,
        RecipientOccurrenceWorkflow.reschedule,
        RescheduleSignal(fire_at_utc=later, schedule_version=2),
    )
    # A skip well past the ORIGINAL fire instant but short of the new one must
    # release nothing.
    original_fire = _aware(occurrence.fire_at_utc)
    await harness.env.sleep(
        original_fire - await harness.env.get_current_time() + datetime.timedelta(days=5)
    )
    await asyncio.sleep(0.5)
    assert harness.whatsapp.sends == []

    await harness.fire(occurrence.id, fire_at=later)
    assert len(harness.whatsapp.sends) == 1


async def test_a_stale_reschedule_is_ignored(harness) -> None:
    """An older schedule version arriving late must not move the fire time."""
    occurrence = await _seeded_and_started(harness)
    await harness.env.sleep(datetime.timedelta(days=1))

    await harness.signal(
        occurrence.id,
        RecipientOccurrenceWorkflow.reschedule,
        RescheduleSignal(fire_at_utc=NOW + datetime.timedelta(days=60), schedule_version=1),
    )
    await asyncio.sleep(0.5)

    status = await harness.status(occurrence.id)
    assert status.schedule_version == 1
    assert status.fire_at_utc == _aware(occurrence.fire_at_utc)


# -- live revalidation (ADR 0031) ----------------------------------------------------


async def test_a_subject_the_policy_now_suppresses_is_not_messaged(harness) -> None:
    occurrence = await _seeded_and_started(harness)
    harness.erp.put(_live_tender("AWARDED"))  # awarded after the plan was built

    await harness.env.sleep(datetime.timedelta(days=60))

    assert await harness.outcome(occurrence.id) == "suppressed"
    assert harness.whatsapp.sends == []


async def test_a_subject_that_vanished_is_suppressed(harness) -> None:
    occurrence = await _seeded_and_started(harness)
    harness.erp.remove(TENDER_A)

    await harness.env.sleep(datetime.timedelta(days=60))

    assert await harness.outcome(occurrence.id) == "suppressed"
    assert harness.whatsapp.sends == []


# -- provider evidence and the Completion Criterion ------------------------------------


async def test_provider_delivery_alone_does_not_satisfy_a_business_acknowledgement(
    harness,
) -> None:
    """Read receipts are not acknowledgement (ADR 0095)."""
    occurrence = await _seeded_and_started(harness)
    await harness.fire(occurrence.id)

    await harness.evidence(occurrence.id, "delivered", "read")
    await harness.settle()
    await _until(lambda: harness._state_is(occurrence.id, "read"))

    assert (await harness.status(occurrence.id)).phase == "awaiting_acknowledgement"


async def test_an_acknowledgement_completes_without_any_provider_evidence(harness) -> None:
    occurrence = await _seeded_and_started(harness)
    await harness.fire(occurrence.id)

    await harness.acknowledge(occurrence.id)
    await harness.settle()

    assert await harness.outcome(occurrence.id) == "satisfied"


# -- escalation (ADR 0094) ---------------------------------------------------------------


async def test_no_acknowledgement_within_the_window_escalates(harness) -> None:
    occurrence = await _seeded_and_started(harness)
    await harness.fire(occurrence.id)

    await harness.expire_window()

    assert await harness.outcome(occurrence.id) == "escalation_evaluated"
    escalations = await harness.escalations_of(occurrence.id)
    assert len(escalations) == 1
    escalation = escalations[0]
    assert escalation.person_resource_id == "person_rajat"  # the Escalation Rule's target
    assert escalation.escalated_from == occurrence.id
    # born scheduled: its fire instant and provenance are frozen at creation
    assert escalation.state == "scheduled"
    # the source keeps its delivery history: marked, never rewritten
    assert (await harness.stored(occurrence.id)).channel_message_ref is not None


async def test_an_escalation_occurrence_never_escalates_again(harness) -> None:
    source = await _seeded_and_started(harness)
    await harness.fire(source.id)
    await harness.expire_window()
    await harness.outcome(source.id)
    escalation = (await harness.escalations_of(source.id))[0]

    await harness.start(escalation)
    await harness.env.sleep(datetime.timedelta(days=60))
    await harness.outcome(escalation.id)

    assert await harness.escalations_of(escalation.id) == []


async def test_a_policy_without_an_escalation_rule_just_closes(harness) -> None:
    occurrence = await _seeded_and_started(harness, escalation=False)
    await harness.fire(occurrence.id)

    await harness.expire_window()

    assert await harness.outcome(occurrence.id) == "escalation_evaluated"
    assert await harness.escalations_of(occurrence.id) == []


async def test_two_recipients_missing_their_window_each_escalate_to_the_manager(
    harness,
) -> None:
    """Several recipients may share one escalation target (ADR 0030/0094)."""
    javed, meera = await _seed(harness, audience=BOTH)
    await _start_all(harness, [javed, meera])
    await harness.fire_all([javed.id, meera.id])
    await harness.expire_window()

    assert await harness.outcome(javed.id) == "escalation_evaluated"
    assert await harness.outcome(meera.id) == "escalation_evaluated"
    assert len(await harness.escalations_of(javed.id)) == 1
    assert len(await harness.escalations_of(meera.id)) == 1


# -- multi-recipient isolation (ADR 0030) ----------------------------------------------------


async def test_one_recipients_outcome_never_touches_a_sibling(harness) -> None:
    javed, meera = await _seed(harness, audience=BOTH)
    await _start_all(harness, [javed, meera])
    await harness.fire_all([javed.id, meera.id])

    await harness.acknowledge(javed.id)
    await harness.settle()
    await harness.expire_window()

    assert await harness.outcome(javed.id) == "satisfied"
    assert await harness.outcome(meera.id) == "escalation_evaluated"
    assert len(harness.whatsapp.sends) == 2


# -- coordinated fan-out (ADR 0105) -----------------------------------------------------------


async def test_a_hundred_recipients_each_get_exactly_one_message(harness) -> None:
    people = tuple(
        PersonReference(installation_id="contact", resource_id=f"person_{i:03d}")
        for i in range(100)
    )
    occurrences = await _seed(harness, audience=people)
    assert len(occurrences) == 100

    await _start_all(harness, occurrences)
    fire = _aware(occurrences[0].fire_at_utc)
    await harness.env.sleep(max(fire - await harness.env.get_current_time(), TICK) + TICK)
    # The worker runs a bounded number of activities at once; with the time-skipping
    # server, queued activities are only dispatched when the clock moves. Nudge it
    # until every message has been released.
    for _ in range(60):
        if len(harness.whatsapp.sends) >= 100:
            break
        await asyncio.sleep(0.5)
        await harness.env.sleep(datetime.timedelta(seconds=1))
    assert len(harness.whatsapp.sends) >= 100

    assert len(harness.whatsapp.sends) == 100
    assert len({s.invocation_id for s in harness.whatsapp.sends}) == 100


async def _async_true(value: bool) -> bool:
    return value


async def _state_is(h: Harness, occurrence_id: str, state: str) -> bool:
    return await h.state_of(occurrence_id) == state


Harness._state_is = _state_is  # type: ignore[attr-defined]
