"""A recipient occurrence from fire to outcome: one Temporal workflow per row (ADR 0027).

The workflow is orchestration only. It never touches the database, the clock, or a
neighbouring App directly; every effect lives in ``activities``. What it enforces is
the order the architecture requires:

    wait until the fire instant -> live revalidation -> render the approved intent
    -> EFFECT BOUNDARY -> release -> wait for provider and business evidence
    -> satisfied, or escalation once the acknowledgement window closes

A crash at any point is safe to replay: ``begin_delivery`` and ``send_prepared`` both
key on a stable invocation id, so a message is released exactly once. A reschedule or
cancellation arriving before the boundary is honoured; after it, the effect stands.
"""

from __future__ import annotations

import asyncio
import datetime
from typing import Literal

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from apps.reminder.app.workflows.activities import (
        BeginDeliveryArgs,
        CloseOccurrenceArgs,
        ForOccurrence,
        RecordOutcomeArgs,
        RevalidationResult,
        begin_delivery,
        close_occurrence,
        evaluate_escalation,
        prepare_message,
        record_outcome,
        resolve_lost_send,
        revalidate,
        send_prepared,
    )
    from contracts.v1.workflow import (
        AcknowledgeSignal,
        CancelSignal,
        ChannelOutcomeSignal,
        OccurrenceInput,
        OccurrenceStatus,
        Phase,
        RescheduleSignal,
    )

#: Outcomes this workflow closes itself. Escalation closes its own transition.
ClosingOutcome = Literal["satisfied", "cancelled", "failed", "suppressed"]

_SHORT = datetime.timedelta(seconds=30)
_SEND_TIMEOUT = datetime.timedelta(seconds=60)
#: Small bounded retries for transient activity failures; nothing here retries forever.
_RETRY = RetryPolicy(maximum_attempts=4)


@workflow.defn
class RecipientOccurrenceWorkflow:
    def __init__(self) -> None:
        self._occurrence_id = ""
        self._phase: Phase = "scheduled"
        self._seen_events: set[str] = set()
        self._fire_at: datetime.datetime | None = None
        self._schedule_version = 1
        self._intent_digest: str | None = None
        self._invocation_id: str | None = None
        self._outcome: str | None = None
        self._pending_reschedule: RescheduleSignal | None = None
        self._cancelled = False
        self._evidence: list[ChannelOutcomeSignal] = []
        self._acknowledged = False

    @workflow.query
    def status(self) -> OccurrenceStatus:
        return OccurrenceStatus(
            phase=self._phase,
            fire_at_utc=self._fire_at,
            schedule_version=self._schedule_version,
            intent_digest=self._intent_digest,
            delivery_invocation_id=self._invocation_id,
            outcome=self._outcome,
        )

    @workflow.signal
    async def reschedule(self, signal: RescheduleSignal) -> None:
        self._pending_reschedule = signal

    @workflow.signal
    async def cancel_occurrence(self, signal: CancelSignal) -> None:
        self._cancelled = True

    @workflow.signal
    async def channel_outcome(self, signal: ChannelOutcomeSignal) -> None:
        if signal.event_id in self._seen_events:
            return  # at-least-once delivery: the same event never applies twice
        self._seen_events.add(signal.event_id)
        self._evidence.append(signal)

    @workflow.signal
    async def acknowledge(self, signal: AcknowledgeSignal) -> None:
        self._acknowledged = True

    @workflow.run
    async def run(self, occurrence: OccurrenceInput) -> str:
        self._occurrence_id = occurrence.occurrence_id
        self._fire_at = occurrence.fire_at_utc
        self._schedule_version = occurrence.schedule_version

        # -- Wait for the fire instant, honouring pre-boundary changes -----------
        while True:
            await self._wait_until(self._fire_at)
            if self._cancelled:
                return await self._finish("cancelled")
            pending = self._pending_reschedule
            self._pending_reschedule = None
            if pending is None or pending.schedule_version <= self._schedule_version:
                break
            self._fire_at = pending.fire_at_utc
            self._schedule_version = pending.schedule_version
            self._phase = "scheduled"

        # -- Live Revalidation (ADR 0031) ---------------------------------------
        self._phase = "revalidating"
        revalidated: RevalidationResult = await workflow.execute_activity(
            revalidate, ForOccurrence(occurrence_id=occurrence.occurrence_id),
            start_to_close_timeout=_SHORT, retry_policy=_RETRY,
        )
        if revalidated.decision == "suppress":
            return await self._finish("suppressed")
        if revalidated.decision == "cancel":
            return await self._finish("cancelled")
        if self._cancelled:
            # a cancel that landed while revalidation ran: still pre-boundary
            return await self._finish("cancelled")

        prepared = await workflow.execute_activity(
            prepare_message, ForOccurrence(occurrence_id=occurrence.occurrence_id),
            start_to_close_timeout=_SHORT, retry_policy=_RETRY,
        )
        self._intent_digest = prepared.intent_digest
        if self._cancelled:
            return await self._finish("cancelled")

        # -- THE EFFECT BOUNDARY (ADR 0092) ------------------------------------
        self._phase = "effect_releasing"
        boundary = await workflow.execute_activity(
            begin_delivery,
            BeginDeliveryArgs(
                occurrence_id=occurrence.occurrence_id,
                intent_ref=prepared.intent_ref,
                intent_digest=prepared.intent_digest,
            ),
            start_to_close_timeout=_SHORT,
        )
        self._invocation_id = boundary.invocation_id

        # -- Release the effect (ADR 0049) -------------------------------------
        self._phase = "delivery_pending"
        sent = await workflow.execute_activity(
            send_prepared, ForOccurrence(occurrence_id=occurrence.occurrence_id),
            start_to_close_timeout=_SEND_TIMEOUT,
        )
        if sent.status == "indeterminate":
            sent = await workflow.execute_activity(
                resolve_lost_send, ForOccurrence(occurrence_id=occurrence.occurrence_id),
                start_to_close_timeout=_SHORT, retry_policy=_RETRY,
            )
        if sent.status == "indeterminate":
            # Neither provably sent nor provably absent: the row is `indeterminate`
            # and stops here for operator resolution (ADR 0049). It is never
            # relabelled `failed` - that would rewrite provider-evidence history.
            return self._halt("indeterminate")
        if sent.status != "released":
            return await self._finish("failed")

        # -- Wait for evidence, then apply the Completion Criterion -------------
        self._phase = "awaiting_acknowledgement"
        window_seconds = (
            revalidated.acknowledgement_window_seconds
            or occurrence.acknowledgement_window_seconds
        )
        deadline = workflow.now() + datetime.timedelta(seconds=window_seconds)
        while not self._acknowledged:
            for event in self._drain_evidence():
                await workflow.execute_activity(
                    record_outcome,
                    RecordOutcomeArgs(
                        occurrence_id=occurrence.occurrence_id, outcome=event.outcome
                    ),
                    start_to_close_timeout=_SHORT, retry_policy=_RETRY,
                )
            if self._acknowledged:
                break
            if not await self._wait_for_evidence_until(deadline):
                break

        if self._acknowledged:
            return await self._finish("satisfied")

        self._phase = "escalating"
        await workflow.execute_activity(
            evaluate_escalation, ForOccurrence(occurrence_id=occurrence.occurrence_id),
            start_to_close_timeout=_SHORT, retry_policy=_RETRY,
        )
        self._outcome = "escalation_evaluated"
        self._phase = "escalation_evaluated"
        return "escalation_evaluated"

    # -- waiting helpers --------------------------------------------------------

    async def _wait_until(self, when: datetime.datetime | None) -> None:
        """Wait until ``when``, or until a cancel or reschedule signal arrives.

        A signal and the timer are raced: whichever happens first wins, so a
        pre-boundary change is honoured immediately and the fire instant is never
        overslept. The timer is what lets time-skipping (and real time) advance.
        """
        if when is None:
            return
        if self._changed():
            return
        wait_for_change = asyncio.create_task(workflow.wait_condition(self._changed))
        sleep = asyncio.create_task(workflow.sleep(when - workflow.now()))
        await workflow.wait([wait_for_change, sleep], return_when=asyncio.FIRST_COMPLETED)

    def _changed(self) -> bool:
        return self._cancelled or self._pending_reschedule is not None

    async def _wait_for_evidence_until(self, deadline: datetime.datetime) -> bool:
        """Wait until evidence or acknowledgement arrives, or ``deadline`` passes.

        Returns True if something arrived. Evidence flips the condition and wakes the
        workflow at once instead of at the next timer tick.
        """
        if self._evidence or self._acknowledged:
            return True
        wait_for_evidence = asyncio.create_task(
            workflow.wait_condition(lambda: bool(self._evidence) or self._acknowledged)
        )
        sleep = asyncio.create_task(workflow.sleep(deadline - workflow.now()))
        await workflow.wait([wait_for_evidence, sleep], return_when=asyncio.FIRST_COMPLETED)
        return bool(self._evidence) or self._acknowledged

    def _drain_evidence(self) -> list[ChannelOutcomeSignal]:
        drained, self._evidence = self._evidence, []
        return drained

    def _halt(self, outcome: Phase) -> str:
        """Stop without closing: the row already carries the terminal state (ADR 0049)."""
        self._outcome = outcome
        self._phase = outcome
        return outcome

    async def _finish(self, outcome: ClosingOutcome) -> str:
        """Record the terminal outcome in the Reminder App, then return it.

        ``escalation_evaluated`` is not closed here: ``evaluate_escalation`` persists
        that transition itself, atomically with the escalation occurrence it creates.
        """
        self._outcome = outcome
        self._phase = outcome
        await workflow.execute_activity(
            close_occurrence,
            CloseOccurrenceArgs(occurrence_id=self._occurrence_id, state=outcome),
            start_to_close_timeout=_SHORT,
            retry_policy=_RETRY,
        )
        return outcome
