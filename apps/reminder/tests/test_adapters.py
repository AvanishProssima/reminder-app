"""The adapters that connect the Reminder App's outbox to Temporal (ADR 0090/0100).

Reconcile never calls Temporal. It commits Lifecycle Events to the outbox in the same
transaction as the state change; the Orchestration Adapter relays them into one
workflow start, signal, or cancel per occurrence, through a deduplicating inbox. The
Delivery Correlation Adapter goes the other way: it turns WhatsApp's Channel Message
Events into signals on the right workflow without interpreting what they mean.
"""

from __future__ import annotations

import datetime

import pytest
from sqlalchemy import select, update

from apps.reminder.app.adapters import (
    ORCHESTRATION_CONSUMER,
    DeliveryCorrelationAdapter,
    OrchestrationAdapter,
)
from apps.reminder.app.database.models import ConsumerInbox, Occurrence, OutboxRecord
from apps.reminder.test_support import FakeWhatsApp
from apps.reminder.tests.scenarios import BOTH, JAVED, apply_plan, tender, tender_release

NOW = datetime.datetime(2026, 7, 16, 12, 0, tzinfo=datetime.UTC)


class FakeTemporal:
    """Records the workflow operations an adapter asks for, without a server."""

    def __init__(self) -> None:
        self.started: list[tuple[str, str, datetime.datetime]] = []
        self.signalled: list[tuple[str, str, object]] = []
        self.cancelled: list[str] = []

    async def start(self, workflow_id: str, occurrence_id: str, fire_at, version: int):
        self.started.append((workflow_id, occurrence_id, fire_at))

    async def signal_reschedule(self, workflow_id: str, fire_at, version: int) -> None:
        self.signalled.append((workflow_id, "reschedule", (fire_at, version)))

    async def signal_cancel(self, workflow_id: str) -> None:
        self.cancelled.append(workflow_id)

    async def signal_outcome(self, workflow_id: str, outcome: str, event_id: str) -> None:
        self.signalled.append((workflow_id, "outcome", (outcome, event_id)))


@pytest.fixture
async def wired(sessions):
    temporal, whatsapp = FakeTemporal(), FakeWhatsApp()
    orchestration = OrchestrationAdapter(sessions=sessions, temporal=temporal)
    correlation = DeliveryCorrelationAdapter(
        sessions=sessions, temporal=temporal, source=whatsapp
    )
    return sessions, temporal, whatsapp, orchestration, correlation


async def _planned(sessions, *, audience=(JAVED,)):
    release = tender_release()
    async with sessions() as session:
        applied = await apply_plan(session, release, [tender("tender_A", audience=audience)])
        await session.commit()
    return applied.occurrences


async def _relay(sessions, adapter, *, rounds=2):
    """Drain the outbox through the adapter, more than once, like a real relay."""
    for _ in range(rounds):
        async with sessions() as session:
            await adapter.relay_once(session)
            await session.commit()


# -- Orchestration Adapter: lifecycle events -> workflows ------------------------


async def test_a_planned_occurrence_starts_exactly_one_workflow(wired) -> None:
    sessions, temporal, _, adapter, _ = wired
    occurrence = (await _planned(sessions))[0]

    await _relay(sessions, adapter)

    assert [(w, o) for w, o, _ in temporal.started] == [
        (f"recipient-occurrence-{occurrence.id}", occurrence.id)
    ]


async def test_relaying_the_same_event_twice_starts_no_second_workflow(wired) -> None:
    sessions, temporal, _, adapter, _ = wired
    await _planned(sessions, audience=BOTH)

    await _relay(sessions, adapter, rounds=5)

    assert len(temporal.started) == 2  # one per recipient, not one per relay


async def test_each_outbox_event_is_consumed_once_even_across_replays(wired) -> None:
    sessions, temporal, _, adapter, _ = wired
    await _planned(sessions, audience=BOTH)

    await _relay(sessions, adapter, rounds=5)

    async with sessions() as session:
        inbox = (await session.execute(select(ConsumerInbox))).scalars().all()
    assert len(inbox) == 2
    assert all(r.status == "applied" for r in inbox)


async def test_a_reschedule_is_forwarded_to_the_running_workflow(wired) -> None:
    sessions, temporal, _, adapter, _ = wired
    release = tender_release()
    async with sessions() as session:
        first = await apply_plan(session, release, [tender("tender_A", audience=(JAVED,))])
        await session.commit()
    await _relay(sessions, adapter)

    async with sessions() as session:
        await apply_plan(
            session, release, [tender("tender_A", due="2026-12-01", audience=(JAVED,))]
        )
        await session.commit()
    await _relay(sessions, adapter)

    workflow_id = f"recipient-occurrence-{first.occurrences[0].id}"
    assert [s for s in temporal.signalled if s[0] == workflow_id and s[1] == "reschedule"]


async def test_a_cancellation_is_forwarded_as_a_cancel(wired) -> None:
    sessions, temporal, _, adapter, _ = wired
    release = tender_release()
    async with sessions() as session:
        first = await apply_plan(session, release, [tender("tender_A", audience=(JAVED,))])
        await session.commit()
    await _relay(sessions, adapter)

    async with sessions() as session:
        await apply_plan(
            session, release, [tender("tender_A", status="AWARDED", audience=(JAVED,))]
        )
        await session.commit()
    await _relay(sessions, adapter)

    assert f"recipient-occurrence-{first.occurrences[0].id}" in temporal.cancelled


async def test_a_stale_event_arriving_after_a_newer_one_is_ignored(wired) -> None:
    """The Reminder event version is an ordering fence (ADR 0090).

    The stale replan of an already-started occurrence must not re-issue a start:
    only the genuine starts go through, the stale event is marked applied unused.
    """
    sessions, temporal, _, adapter, _ = wired
    first, second = await _planned(sessions, audience=BOTH)
    await _relay(sessions, adapter)
    assert len(temporal.started) == 2

    # a stale "planned" event (version 0) lands after both workflows are running
    async with sessions() as session:
        session.add(
            OutboxRecord(
                aggregate_type="recipient_occurrence",
                aggregate_id=first.id,
                event_type="reminder.recipient-occurrence.planned/v1",
                payload_digest="sha256:stale",
                version=0,
            )
        )
        await session.commit()
    await _relay(sessions, adapter)

    assert len(temporal.started) == 2  # the stale event contributed no start
    async with sessions() as session:
        stale_receipt = (
            await session.execute(
                select(ConsumerInbox).where(
                    ConsumerInbox.consumer_id == ORCHESTRATION_CONSUMER,
                    ConsumerInbox.applied_version == 0,
                )
            )
        ).scalar_one()
    assert stale_receipt.status == "applied"  # consumed, deliberately unused


# -- Delivery Correlation Adapter: provider events -> signals ----------------------


async def test_a_channel_message_event_signals_the_owning_workflow(wired) -> None:
    sessions, temporal, whatsapp, _, correlation = wired
    occurrence = (await _planned(sessions))[0]
    invocation = f"delivery-{occurrence.id}"
    async with sessions() as session:
        await session.execute(
            update(Occurrence)
            .where(Occurrence.id == occurrence.id)
            .values(state="delivery_pending", delivery_invocation_id=invocation)
        )
        await session.commit()

    await whatsapp.send_prepared(await _send_request(whatsapp, invocation, occurrence.id))
    whatsapp.emit(invocation, "delivered")

    async with sessions() as session:
        await correlation.relay_once(session)
        await session.commit()

    signals = [s for s in temporal.signalled if s[1] == "outcome"]
    assert signals == [
        (f"recipient-occurrence-{occurrence.id}", "outcome", ("delivered", "evt_0001"))
    ]


async def test_a_duplicate_provider_event_signals_only_once(wired) -> None:
    sessions, temporal, whatsapp, _, correlation = wired
    occurrence = (await _planned(sessions))[0]
    invocation = f"delivery-{occurrence.id}"
    async with sessions() as session:
        await session.execute(
            update(Occurrence)
            .where(Occurrence.id == occurrence.id)
            .values(state="delivery_pending", delivery_invocation_id=invocation)
        )
        await session.commit()
    await whatsapp.send_prepared(await _send_request(whatsapp, invocation, occurrence.id))
    whatsapp.emit(invocation, "delivered")

    for _ in range(3):  # the same event redelivered by the broker
        async with sessions() as session:
            await correlation.relay_once(session)
            await session.commit()

    assert len([s for s in temporal.signalled if s[1] == "outcome"]) == 1


async def _send_request(whatsapp: FakeWhatsApp, invocation: str, occurrence_id: str):
    from contracts.v1.delivery import PrepareRequest, SendPreparedRequest
    from contracts.v1.identifiers import PersonReference

    intent = await whatsapp.prepare(
        PrepareRequest(template_id="t", template_version=1, variables={})
    )
    return SendPreparedRequest(
        intent_ref=intent.intent_ref,
        intent_digest=intent.intent_digest,
        person=PersonReference(installation_id="contact", resource_id="person_javed"),
        business_reference=occurrence_id,
        invocation_id=invocation,
    )
