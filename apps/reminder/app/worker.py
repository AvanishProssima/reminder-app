"""The Reminder App worker: polls Temporal and relays both adapters.

One process serves three concerns, each on its own task:

- the Recipient Occurrence worker, which executes workflows and their activities;
- the Orchestration Adapter relay, which turns committed Lifecycle Events into
  workflow starts, reschedules, and cancels (ADR 0090);
- the Delivery Correlation relay, which turns Channel Message Events into signals
  (ADR 0100).

Every pass is idempotent, so a crash at any point is recovered by the next pass.
"""

from __future__ import annotations

import asyncio
import datetime
import logging

from temporalio.client import Client
from temporalio.common import WorkflowIDReusePolicy
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError
from temporalio.worker import Worker

from apps.reminder.app.adapters import DeliveryCorrelationAdapter, OrchestrationAdapter
from apps.reminder.app.database import make_engine, make_session_factory
from apps.reminder.app.settings import settings
from apps.reminder.app.workflows import RecipientOccurrenceWorkflow
from apps.reminder.app.workflows.activities import (
    ALL_ACTIVITIES,
    ActivityContext,
    set_activity_context,
)
from contracts.v1.delivery import ProviderOutcome

logger = logging.getLogger(__name__)

RELAY_INTERVAL = datetime.timedelta(seconds=1)


class TemporalGateway:
    """The adapter-facing port over a real Temporal client, with idempotent starts."""

    def __init__(self, client: Client, task_queue: str) -> None:
        self._client = client
        self._task_queue = task_queue

    async def start(self, workflow_id: str, occurrence_id: str, fire_at, version: int):
        """Start (or confirm) the occurrence workflow.

        The workflow id IS the occurrence id, so an already-running workflow is the
        idempotent-success outcome for a replayed event (ADR 0027), not an error.
        """
        from apps.reminder.app.database import as_utc
        from contracts.v1.workflow import OccurrenceInput

        try:
            return await self._client.start_workflow(
                RecipientOccurrenceWorkflow.run,
                OccurrenceInput(
                    occurrence_id=occurrence_id,
                    fire_at_utc=as_utc(fire_at),
                    schedule_version=version,
                ),
                id=workflow_id,
                task_queue=self._task_queue,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )
        except WorkflowAlreadyStartedError:
            logger.info("workflow %s already running; replay treated as success", workflow_id)
            return None

    async def signal_reschedule(self, workflow_id: str, fire_at, version: int) -> None:
        from apps.reminder.app.database import as_utc
        from contracts.v1.workflow import RescheduleSignal

        try:
            await self._client.get_workflow_handle(workflow_id).signal(
                RecipientOccurrenceWorkflow.reschedule,
                RescheduleSignal(fire_at_utc=as_utc(fire_at), schedule_version=version),
            )
        except RPCError:
            logger.warning("reschedule for finished workflow %s ignored", workflow_id)

    async def signal_cancel(self, workflow_id: str) -> None:
        from contracts.v1.workflow import CancelSignal

        try:
            await self._client.get_workflow_handle(workflow_id).signal(
                RecipientOccurrenceWorkflow.cancel_occurrence, CancelSignal()
            )
        except RPCError:
            logger.warning("cancel for finished workflow %s ignored", workflow_id)

    async def signal_outcome(
        self, workflow_id: str, outcome: ProviderOutcome, event_id: str
    ) -> None:
        from contracts.v1.workflow import ChannelOutcomeSignal

        try:
            await self._client.get_workflow_handle(workflow_id).signal(
                RecipientOccurrenceWorkflow.channel_outcome,
                ChannelOutcomeSignal(outcome=outcome, event_id=event_id),
            )
        except RPCError:
            logger.warning("outcome for finished workflow %s ignored", workflow_id)

    async def signal_acknowledged(self, workflow_id: str) -> None:
        from contracts.v1.workflow import AcknowledgeSignal

        await self._client.get_workflow_handle(workflow_id).signal(
            RecipientOccurrenceWorkflow.acknowledge,
            AcknowledgeSignal(acknowledged_at=datetime.datetime.now(datetime.UTC)),
        )


async def run(*, temporal_address: str | None = None, source=None, delivery=None) -> None:
    """Run the worker and both relays until cancelled.

    ``source`` and ``delivery`` are the ERP and WhatsApp seams. Until those Apps exist
    behind the Gateway the in-process contract fakes stand in for them; a caller with
    real ones passes them here and nothing else changes.
    """
    from apps.reminder.test_support import FakeErp, FakeWhatsApp

    address = temporal_address or settings.temporal_address
    engine = make_engine(settings.database_url)
    sessions = make_session_factory(engine)
    delivery = delivery or FakeWhatsApp()
    source = source or FakeErp()
    if isinstance(delivery, FakeWhatsApp) or isinstance(source, FakeErp):
        logger.warning(
            "running on in-process contract fakes - NOTHING real will be sent; "
            "pass real source/delivery ports for production"
        )
    set_activity_context(ActivityContext(sessions=sessions, delivery=delivery, source=source))

    client = await Client.connect(
        address, namespace=settings.temporal_namespace, data_converter=pydantic_data_converter
    )
    gateway = TemporalGateway(client, settings.temporal_task_queue)
    orchestration = OrchestrationAdapter(sessions=sessions, temporal=gateway)
    correlation = DeliveryCorrelationAdapter(
        sessions=sessions, temporal=gateway, source=delivery
    )

    async def relay_forever(adapter) -> None:
        while True:
            try:
                async with sessions() as session:
                    await adapter.relay_once(session)
                    await session.commit()
            except Exception:
                logger.exception("relay pass failed; retrying next tick")
            await asyncio.sleep(RELAY_INTERVAL.total_seconds())

    async with Worker(
        client,
        task_queue=settings.temporal_task_queue,
        workflows=[RecipientOccurrenceWorkflow],
        activities=ALL_ACTIVITIES,
    ):
        logger.info("reminder worker polling %s on %s", address, settings.temporal_task_queue)
        await asyncio.gather(
            relay_forever(orchestration),
            relay_forever(correlation),
        )
