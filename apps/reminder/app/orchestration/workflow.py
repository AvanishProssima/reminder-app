"""Recipient Occurrence workflow (ADR 0027) — one Temporal workflow per occurrence.

The workflow is the executing orchestrator for the pure occurrence state machine
in :mod:`apps.reminder.app.occurrence`. It is **deterministic and replay-safe**:
all I/O (ERP revalidation, channel prepare/send, provider reconciliation) goes
through activities; all state transitions reuse the pure FSM, including the
Effect Boundary fence (``ready -> effect_releasing``), which is crossed in
*workflow state* before the send activity is awaited. The send idempotency key
(``invocation_id``) is derived deterministically from the occurrence + the
content-addressed intent digest, so a crash-retry replays the same boundary and
produces no duplicate provider effect.

Lifecycle driven (PLAN M6):
    wait -> revalidate -> prepare -> envelope check -> EFFECT BOUNDARY
        -> send-prepared -> [indeterminate reconcile] -> channel events
        -> completion / escalation / correction
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from temporalio import activity, workflow
from temporalio.common import RetryPolicy

from apps.reminder.app import occurrence as occ
from apps.reminder.app.orchestration.provider import (
    ChannelProvider,
    Revalidator,
)
from contracts.v1.channel import PreparedSendRequest
from contracts.v1.completion import CompletionCriterion, completion_satisfied
from contracts.v1.identifiers import PersonReference, ResourceReference
from contracts.v1.occurrence import (
    RecipientOccurrence,
    RecipientOccurrenceState,
)
from contracts.v1.plan import ScheduleIntent

if TYPE_CHECKING:
    from temporalio.worker import Worker

#: Activity task queue used by the occurrence worker.
TASK_QUEUE = "reminder.recipient-occurrence"

#: Poll cadence for the pre-boundary cancel-vs-fire wait (keeps it responsive).
_WAIT_POLL = datetime.timedelta(seconds=0.05)

#: Conservative retry policy for provider sends: transient crashes are retried a
#: bounded number of times before the workflow declares the send indeterminate.
_SEND_RETRY = RetryPolicy(
    initial_interval=datetime.timedelta(milliseconds=10),
    backoff_coefficient=1.0,
    maximum_interval=datetime.timedelta(milliseconds=50),
    maximum_attempts=3,
)


# --------------------------------------------------------------------------- #
# Temporal-serializable inputs / outputs (dataclasses; no Pydantic in state).
# --------------------------------------------------------------------------- #


@dataclass
class OccurrenceInput:
    """Initial workflow input, converted by the adapter from the Pydantic request.

    Datetimes are carried as ISO 8601 strings: the Temporal default payload
    converter does not round-trip ``datetime`` in typed dataclass fields, so the
    boundary types stay converter-native and parsing happens inside the workflow.
    """

    occurrence_id: str
    reminder_key: str
    obligation_id: str
    subject: dict
    recipient: dict
    schedule: dict
    fire_at_utc: str
    provenance: dict
    completion_criterion: str = "provider_accepted"
    deadline_utc: str | None = None


@dataclass
class RevalidateInput:
    subject: dict
    schedule: dict
    fire_at_utc: str


@dataclass
class PrepareInput:
    occurrence_id: str
    recipient: dict
    subject: dict
    action_digest: str | None = None


@dataclass
class EnvelopeInput:
    envelope_check_digest: str
    intent_digest: str


@dataclass
class PrepareResult:
    intent_digest: str
    prepared_message_ref: str
    envelope_check_digest: str


@dataclass
class SendInput:
    occurrence_id: str
    recipient: dict
    intent_digest: str
    prepared_message_ref: str
    invocation_id: str


@dataclass
class SendResult:
    provider_invocation_id: str
    outcome: str
    accepted_at: str


@dataclass
class ProjectionInput:
    occurrence_id: str
    state: str
    intent_digest: str | None = None
    invocation_id: str | None = None
    boundary_at: str | None = None


@dataclass
class ActionIssueInput:
    occurrence_id: str
    expires_at: str


class WorkflowProjector(Protocol):
    async def project(self, request: ProjectionInput) -> None: ...

    async def issue_action(self, occurrence_id: str, expires_at: str) -> str: ...


class NoopWorkflowProjector:
    async def project(self, request: ProjectionInput) -> None:
        _ = request

    async def issue_action(self, occurrence_id: str, expires_at: str) -> str:
        _ = (occurrence_id, expires_at)
        return ""


@dataclass
class ChannelEventSignal:
    """A channel message event delivered as a workflow signal."""

    kind: str
    observed_at: str
    provider_message_ref: str = ""


@dataclass
class OccurrenceRuntime:
    """Workflow-held mirror of the pure FSM fields (Temporal-durable state)."""

    occurrence_id: str
    reminder_key: str
    obligation_id: str
    state: str = RecipientOccurrenceState.planned.value
    fire_at_utc: datetime.datetime | None = None
    rendered_intent_digest: str | None = None
    delivery_invocation_id: str | None = None
    effect_boundary_at: datetime.datetime | None = None
    version: int = 1


# --------------------------------------------------------------------------- #
# Activities — the only place I/O happens. Dependencies are injected.
# --------------------------------------------------------------------------- #


class OccurrenceActivities:
    """Activity implementation backed by the injected ERP + channel seams."""

    def __init__(
        self,
        revalidator: Revalidator,
        provider: ChannelProvider,
        projector: WorkflowProjector,
    ) -> None:
        self.revalidator = revalidator
        self.provider = provider
        self.projector = projector

    @activity.defn
    async def project_state(self, request: ProjectionInput) -> None:
        await self.projector.project(request)

    @activity.defn
    async def issue_acknowledgement_action(
        self, request: ActionIssueInput
    ) -> str:
        return await self.projector.issue_action(request.occurrence_id, request.expires_at)

    @activity.defn
    async def revalidate(self, request: RevalidateInput) -> bool:
        subject = ResourceReference(**request.subject)
        schedule = ScheduleIntent(**request.schedule)
        fire_at = datetime.datetime.fromisoformat(request.fire_at_utc)
        return await self.revalidator.revalidate(subject, schedule, fire_at)

    @activity.defn
    async def prepare(self, request: PrepareInput) -> PrepareResult:
        recipient = PersonReference(**request.recipient)
        subject = ResourceReference(**request.subject)
        intent = await self.provider.prepare(
            request.occurrence_id, recipient, subject, request.action_digest
        )
        return PrepareResult(
            intent_digest=intent.intent_digest,
            prepared_message_ref=intent.prepared_message_ref,
            envelope_check_digest=intent.envelope_check_digest,
        )

    @activity.defn
    async def envelope_check(self, request: EnvelopeInput) -> str:
        # Minimal Effect Envelope validation: the seam asserts the prepared
        # message is bound to the policy via its digest. A real backing App
        # performs the full envelope comparison; here the digest is carried
        # forward so the boundary records it.
        return request.envelope_check_digest

    @activity.defn
    async def send_prepared(self, request: SendInput) -> SendResult:
        recipient = PersonReference(**request.recipient)
        req = PreparedSendRequest(
            occurrence_id=request.occurrence_id,
            recipient=recipient,
            intent_digest=request.intent_digest,
            prepared_message_ref=request.prepared_message_ref,
            invocation_id=request.invocation_id,
        )
        receipt = await self.provider.send_prepared(req)
        return SendResult(
            provider_invocation_id=receipt.provider_invocation_id,
            outcome=receipt.outcome,
            accepted_at=receipt.accepted_at.isoformat(),
        )

    @activity.defn
    async def reconcile_outcome(self, invocation_id: str) -> str | None:
        outcome = await self.provider.reconcile_outcome(invocation_id)
        return "" if outcome is None else str(outcome)


def build_worker(
    client: object,
    *,
    revalidator: Revalidator,
    provider: ChannelProvider,
    projector: WorkflowProjector | None = None,
    task_queue: str = TASK_QUEUE,
) -> Worker:
    """Construct a Worker hosting the occurrence workflow + injected activities.

    Activities must be registered as *bound methods* so they keep their
    ``@activity.defn`` attributes; the instance carries the injected seams.
    """
    instance = OccurrenceActivities(revalidator, provider, projector or NoopWorkflowProjector())
    from temporalio.worker import Worker  # local import keeps the workflow module
    # import-light for static analysis of the pure FSM bridge.

    return Worker(
        client,  # type: ignore[arg-type]
        task_queue=task_queue,
        workflows=[RecipientOccurrenceWorkflow],
        activities=[
            instance.revalidate,
            instance.prepare,
            instance.envelope_check,
            instance.send_prepared,
            instance.reconcile_outcome,
            instance.project_state,
            instance.issue_acknowledgement_action,
        ],
    )


# --------------------------------------------------------------------------- #
# Workflow
# --------------------------------------------------------------------------- #


@workflow.defn
class RecipientOccurrenceWorkflow:
    """Drives one Recipient Occurrence from ``planned`` to a terminal state."""

    def __init__(self) -> None:
        self.rt: OccurrenceRuntime | None = None
        self.input: OccurrenceInput | None = None
        self._fire_at: datetime.datetime | None = None
        self._deadline: datetime.datetime | None = None
        self._cancel_requested: bool = False
        self._pending_events: list[ChannelEventSignal] = []
        self._has_business_ack: bool = False
        self._escalate_requested: bool = False

    # -- pure FSM bridge ---------------------------------------------------- #

    def _model(self) -> RecipientOccurrence:
        assert self.rt is not None
        return RecipientOccurrence(
            id=self.rt.occurrence_id,
            reminder_key=self.rt.reminder_key,
            obligation_id=self.rt.obligation_id,
            state=RecipientOccurrenceState(self.rt.state),
            fire_at_utc=self.rt.fire_at_utc,
            rendered_intent_digest=self.rt.rendered_intent_digest,
            delivery_invocation_id=self.rt.delivery_invocation_id,
            effect_boundary_at=self.rt.effect_boundary_at,
            version=self.rt.version,
        )

    def _sync(self, model: RecipientOccurrence) -> None:
        assert self.rt is not None
        self.rt.state = model.state.value
        self.rt.rendered_intent_digest = model.rendered_intent_digest
        self.rt.delivery_invocation_id = model.delivery_invocation_id
        self.rt.effect_boundary_at = model.effect_boundary_at
        self.rt.version = model.version

    # -- signals / queries -------------------------------------------------- #

    @workflow.signal
    async def cancel(self) -> None:
        """Pre-boundary cancellation request (ADR 0092)."""
        self._cancel_requested = True

    @workflow.signal
    async def channel_event(self, event: ChannelEventSignal) -> None:
        self._pending_events.append(event)

    @workflow.signal
    async def business_acknowledged(self) -> None:
        self._has_business_ack = True

    @workflow.signal
    async def escalate(self) -> None:
        self._escalate_requested = True

    @workflow.query
    def current_state(self) -> str:
        return "" if self.rt is None else self.rt.state

    @workflow.query
    def current_version(self) -> int:
        return 0 if self.rt is None else self.rt.version

    # -- run ---------------------------------------------------------------- #

    @workflow.run
    async def run(self, request: OccurrenceInput) -> str:
        self.input = request
        self._fire_at = datetime.datetime.fromisoformat(request.fire_at_utc)
        self._deadline = (
            datetime.datetime.fromisoformat(request.deadline_utc)
            if request.deadline_utc
            else None
        )
        self.rt = OccurrenceRuntime(
            occurrence_id=request.occurrence_id,
            reminder_key=request.reminder_key,
            obligation_id=request.obligation_id,
            state=RecipientOccurrenceState.scheduled.value,
            fire_at_utc=self._fire_at,
        )

        await self._wait_until_fire_or_cancel()
        if self._cancel_requested and self._pre_boundary():
            self._sync(occ.cancel(self._model()))
            await self._project()
            return self.rt.state

        # revalidate
        self._sync(occ.begin_revalidation(self._model()))
        await self._project()
        valid: bool = await workflow.execute_activity(
            "revalidate",
            RevalidateInput(
                subject=request.subject,
                schedule=request.schedule,
                fire_at_utc=request.fire_at_utc,
            ),
            result_type=bool,
            start_to_close_timeout=datetime.timedelta(seconds=5),
        )
        if not valid:
            self._sync(occ.suppress(self._model()))
            await self._project()
            return self.rt.state

        self._sync(occ.mark_ready(self._model()))
        await self._project()

        action_digest: str | None = None
        if request.completion_criterion == "business_acknowledgement":
            issued_digest: str = await workflow.execute_activity(
                "issue_acknowledgement_action",
                ActionIssueInput(
                    occurrence_id=request.occurrence_id,
                    expires_at=(workflow.now() + datetime.timedelta(days=7)).isoformat(),
                ),
                result_type=str,
                start_to_close_timeout=datetime.timedelta(seconds=5),
            )
            action_digest = issued_digest or None

        # prepare (deterministic digest)
        prepared: PrepareResult = await workflow.execute_activity(
            "prepare",
            PrepareInput(
                occurrence_id=request.occurrence_id,
                recipient=request.recipient,
                subject=request.subject,
                action_digest=action_digest,
            ),
            result_type=PrepareResult,
            start_to_close_timeout=datetime.timedelta(seconds=5),
        )
        envelope: str = await workflow.execute_activity(
            "envelope_check",
            EnvelopeInput(
                envelope_check_digest=prepared.envelope_check_digest,
                intent_digest=prepared.intent_digest,
            ),
            result_type=str,
            start_to_close_timeout=datetime.timedelta(seconds=5),
        )
        _ = envelope  # carried into the boundary record below

        # ---- EFFECT BOUNDARY (point of no return, ADR 0092) ---------------- #
        # invocation_id is deterministic so a crash-retry replays the SAME
        # boundary; begin_delivery is idempotent for identical intent+invocation.
        invocation_id = f"send:{request.occurrence_id}:{prepared.intent_digest}"
        boundary_at = workflow.now()
        self._sync(
            occ.begin_delivery(
                self._model(), prepared.intent_digest, invocation_id, boundary_at
            )
        )
        await self._project()

        # send-prepared (idempotent on invocation_id; crashes retry safely)
        try:
            receipt: SendResult = await workflow.execute_activity(
                "send_prepared",
                SendInput(
                    occurrence_id=request.occurrence_id,
                    recipient=request.recipient,
                    intent_digest=prepared.intent_digest,
                    prepared_message_ref=prepared.prepared_message_ref,
                    invocation_id=invocation_id,
                ),
                result_type=SendResult,
                start_to_close_timeout=datetime.timedelta(seconds=5),
                retry_policy=_SEND_RETRY,
            )
        except Exception:
            return await self._handle_indeterminate(invocation_id)

        self._sync(occ.mark_delivery_pending(self._model()))
        await self._project()
        outcome = self._normalize_outcome(receipt.outcome)
        self._sync(occ.apply_provider_outcome(self._model(), outcome))
        await self._project()
        return await self._await_completion_or_terminal()

    # -- helpers ------------------------------------------------------------ #

    def _pre_boundary(self) -> bool:
        assert self.rt is not None
        return self.rt.state in {
            RecipientOccurrenceState.planned.value,
            RecipientOccurrenceState.scheduled.value,
            RecipientOccurrenceState.revalidating.value,
            RecipientOccurrenceState.ready.value,
        }

    async def _wait_until_fire_or_cancel(self) -> None:
        assert self.input is not None and self.rt is not None
        assert self._fire_at is not None
        while not self._cancel_requested:
            remaining = (self._fire_at - workflow.now()).total_seconds()
            if remaining <= 0:
                return
            try:
                await workflow.wait_condition(
                    lambda: self._cancel_requested,
                    timeout=min(remaining, _WAIT_POLL.total_seconds()),
                )
            except TimeoutError:
                continue

    async def _handle_indeterminate(self, invocation_id: str) -> str:
        assert self.rt is not None and self.input is not None
        self._sync(occ.mark_indeterminate(self._model()))
        await self._project()
        resolved: str | None = await workflow.execute_activity(
            "reconcile_outcome",
            invocation_id,
            result_type=str,
            start_to_close_timeout=datetime.timedelta(seconds=5),
        )
        if resolved in {"provider_accepted", "delivered", "read"}:
            self._sync(occ.progress_evidence(self._model(), self._normalize_outcome(resolved)))
            await self._project()
            return await self._await_completion_or_terminal()
        if resolved == "failed":
            self._sync(occ.progress_evidence(self._model(), "failed"))
            await self._project()
            return self.rt.state
        return self.rt.state  # remains indeterminate

    async def _await_completion_or_terminal(self) -> str:
        assert self.rt is not None and self.input is not None
        criterion: CompletionCriterion = self.input.completion_criterion  # type: ignore[assignment]
        if self._is_satisfied(criterion):
            self._sync(occ.satisfy(self._model()))
            return self.rt.state

        # Wait for channel events / escalation / deadline, re-checking completion.
        deadline = self._deadline
        while True:
            if self._escalate_requested:
                # Escalation produces a NEW occurrence (escalation.py); this
                # workflow records the source as escalation_evaluated, leaving
                # its delivery evidence immutable.
                self.rt.state = RecipientOccurrenceState.escalation_evaluated.value
                self.rt.version += 1
                return self.rt.state
            self._drain_pending_events()
            if self._is_satisfied(criterion):
                self._sync(occ.satisfy(self._model()))
                return self.rt.state
            if self.rt.state == RecipientOccurrenceState.failed.value:
                return self.rt.state

            timeout = self._remaining_deadline(deadline)
            try:
                await workflow.wait_condition(
                    lambda: (
                        bool(self._pending_events)
                        or self._has_business_ack
                        or self._escalate_requested
                    ),
                    timeout=timeout,
                )
            except TimeoutError:
                if deadline is not None and workflow.now() >= deadline:
                    self.rt.state = RecipientOccurrenceState.escalation_evaluated.value
                    self.rt.version += 1
                    return self.rt.state

    def _remaining_deadline(self, deadline: datetime.datetime | None) -> float:
        if deadline is None:
            return 5.0
        return max((deadline - workflow.now()).total_seconds(), 0.01)

    async def _project(self) -> None:
        assert self.rt is not None
        await workflow.execute_activity(
            "project_state",
            ProjectionInput(
                occurrence_id=self.rt.occurrence_id,
                state=self.rt.state,
                intent_digest=self.rt.rendered_intent_digest,
                invocation_id=self.rt.delivery_invocation_id,
                boundary_at=(
                    self.rt.effect_boundary_at.isoformat()
                    if self.rt.effect_boundary_at is not None
                    else None
                ),
            ),
            start_to_close_timeout=datetime.timedelta(seconds=5),
        )

    def _drain_pending_events(self) -> None:
        assert self.rt is not None
        events = list(self._pending_events)
        self._pending_events.clear()
        for event in events:
            outcome = self._normalize_outcome(event.kind)
            if outcome in {"provider_accepted", "delivered", "read"}:
                ranks = {"indeterminate": 0, "provider_accepted": 1, "delivered": 2, "read": 3}
                if ranks.get(self.rt.state, -1) <= ranks[outcome]:
                    self._sync(occ.progress_evidence(self._model(), outcome))
            elif outcome == "failed":
                self._sync(occ.progress_evidence(self._model(), "failed"))

    def _is_satisfied(self, criterion: CompletionCriterion) -> bool:
        assert self.rt is not None
        return completion_satisfied(
            criterion,
            RecipientOccurrenceState(self.rt.state),
            self._has_business_ack,
        )

    @staticmethod
    def _normalize_outcome(raw: str) -> occ.ProviderOutcome:
        if raw not in ("provider_accepted", "delivered", "read", "failed"):
            raise ValueError(f"unknown channel outcome: {raw}")
        return raw  # type: ignore[return-value]
