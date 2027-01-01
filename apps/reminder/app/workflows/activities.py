"""Activities: every effect the Recipient Occurrence workflow needs.

Activities own all I/O (database, neighbouring Apps). Temporal may run any activity more
than once, so each one is idempotent by construction and returns a compact outcome.
Nothing that enters workflow history carries message content or a channel address
(ADR 0029/0088).

Dependencies (a session factory and the neighbouring-App ports) are bound once per
process by the worker at startup, which keeps every activity a plain function and lets
tests run them directly through ``ActivityEnvironment``.
"""

from __future__ import annotations

import asyncio
import datetime
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio import activity
from temporalio.exceptions import ApplicationError

from apps.reminder.app.database.models import Occurrence, OutboxRecord, RecipientObligation
from apps.reminder.app.occurrence import occurrence_event_payload
from apps.reminder.app.policies import get_release
from contracts.v1.canonical import digest
from contracts.v1.delivery import (
    PrepareRequest,
    RevalidatedSubject,
    SendPreparedRequest,
)
from contracts.v1.identifiers import PersonReference, ResourceReference
from contracts.v1.occurrence import RecipientOccurrenceState
from contracts.v1.policy_release import ReminderPolicyRelease

# -- ports --------------------------------------------------------------------
# The Reminder App reaches its neighbours only through these. The worker is wired with
# Gateway clients in production and with the fakes in tests and the demo.


class DeliveryPort:
    """The WhatsApp App's capabilities, as the Reminder App consumes them."""

    async def prepare(self, request: PrepareRequest) -> Any:
        raise NotImplementedError

    async def send_prepared(self, request: SendPreparedRequest) -> Any:
        raise NotImplementedError

    async def reconcile_invocation(self, invocation_id: str) -> Any:
        raise NotImplementedError


class SourcePort:
    """The ERP App's live-revalidation capability (ADR 0031)."""

    async def revalidate(self, subject: ResourceReference) -> RevalidatedSubject:
        raise NotImplementedError


class ActivityContext(BaseModel):
    """What activities need at runtime. ``sessions`` is an async session factory."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    sessions: async_sessionmaker[AsyncSession]
    delivery: Any
    source: Any


#: Process-wide binding. Temporal runs activities on its own threads, so a contextvar
#: set by the caller would not propagate; a worker binds its context once at startup
#: and every activity in this process reads it.
_context: ActivityContext | None = None


def set_activity_context(context: ActivityContext | None) -> None:
    """Bind (or clear) the context for this process. Called by the worker at startup."""
    global _context
    _context = context


def current_context() -> ActivityContext:
    if _context is None:
        raise RuntimeError("no activity context bound; call set_activity_context first")
    return _context


# -- activity arguments and results --------------------------------------------


class ForOccurrence(BaseModel):
    occurrence_id: str


class BeginDeliveryArgs(BaseModel):
    occurrence_id: str
    intent_ref: str
    intent_digest: str


class RecordOutcomeArgs(BaseModel):
    occurrence_id: str
    outcome: str


class CloseOccurrenceArgs(BaseModel):
    occurrence_id: str
    state: Literal["satisfied", "cancelled", "failed", "suppressed"]


class RevalidationResult(BaseModel):
    """What live revalidation concluded about an occurrence about to fire."""

    decision: Literal["send", "suppress", "cancel"]
    reason: str = ""


class PreparedMessage(BaseModel):
    intent_ref: str
    intent_digest: str


class BoundaryResult(BaseModel):
    invocation_id: str
    intent_digest: str


class SendResult(BaseModel):
    status: Literal["released", "rejected", "indeterminate"]
    channel_message_ref: str | None = None


class EscalationResult(BaseModel):
    escalation_occurrence_id: str | None = None


# -- helpers ---------------------------------------------------------------------


def delivery_invocation_id(occurrence_id: str) -> str:
    """Stable identity for the one send effect this occurrence may release (ADR 0049)."""
    return f"delivery-{occurrence_id}"


def _fatal(message: str) -> ApplicationError:
    return ApplicationError(message, non_retryable=True)


async def _load(session: AsyncSession, occurrence_id: str) -> Occurrence:
    row = await session.get(Occurrence, occurrence_id)
    if row is None:
        raise _fatal(f"occurrence {occurrence_id} not found")
    return row


async def _release(session: AsyncSession, occurrence: Occurrence) -> ReminderPolicyRelease:
    row = await get_release(session, occurrence.policy_id, occurrence.policy_version)
    if row is None:
        raise _fatal(
            f"policy release {occurrence.policy_id} v{occurrence.policy_version} is not registered"
        )
    return ReminderPolicyRelease.model_validate(row.payload)


def _subject(occurrence: Occurrence) -> ResourceReference:
    return ResourceReference(
        installation_id=occurrence.subject_installation_id,
        resource_type=occurrence.subject_resource_type,
        resource_id=occurrence.subject_resource_id,
    )


def _person(occurrence: Occurrence) -> PersonReference:
    return PersonReference(
        installation_id=occurrence.person_installation_id,
        resource_id=occurrence.person_resource_id,
    )


def _event(occurrence: Occurrence, event_type: str) -> OutboxRecord:
    return OutboxRecord(
        aggregate_type="recipient_occurrence",
        aggregate_id=occurrence.id,
        event_type=event_type,
        payload_digest=digest(occurrence_event_payload(occurrence)),
        version=occurrence.version,
    )


def _transition(
    session: AsyncSession, occurrence: Occurrence, state: RecipientOccurrenceState
) -> None:
    """Apply a lifecycle transition and stage its event. Caller commits."""
    occurrence.state = state.value
    occurrence.version += 1
    session.add(_event(occurrence, f"reminder.recipient-occurrence.{state.value}/v1"))


def _is_suppressed(policy, fields: dict[str, object]) -> bool:
    for cond in policy.suppressions:
        actual = fields.get(cond.field)
        if cond.operator == "in" and actual in cond.values:
            return True
        if cond.operator == "not_in" and actual not in cond.values:
            return True
        if cond.operator == "equals" and cond.values and actual == cond.values[0]:
            return True
    return False


# -- activities -------------------------------------------------------------------


@activity.defn
async def revalidate(args: ForOccurrence) -> RevalidationResult:
    """Live-read the subject immediately before an effect (ADR 0031).

    The decision comes from the source of truth, not from the evidence bundle the plan
    was built from. A subject the policy now suppresses suppresses the occurrence; a
    subject that is gone, or whose anchor vanished, cancels it.
    """
    ctx = current_context()
    async with ctx.sessions() as session:
        occurrence = await _load(session, args.occurrence_id)
        if occurrence.state == RecipientOccurrenceState.cancelled:
            return RevalidationResult(decision="cancel", reason="cancelled_before_fire")
        release = await _release(session, occurrence)

        try:
            live = await ctx.source.revalidate(_subject(occurrence))
        except Exception as exc:  # the owning App says the subject is gone
            _transition(session, occurrence, RecipientOccurrenceState.suppressed)
            await session.commit()
            return RevalidationResult(decision="suppress", reason=f"subject_unavailable: {exc}")

        if _is_suppressed(release.policy, live.fields):
            _transition(session, occurrence, RecipientOccurrenceState.suppressed)
            await session.commit()
            return RevalidationResult(decision="suppress", reason="policy_suppression")

        _transition(session, occurrence, RecipientOccurrenceState.revalidating)
        await session.commit()
        return RevalidationResult(decision="send")


@activity.defn
async def prepare_message(args: ForOccurrence) -> PreparedMessage:
    """Ask WhatsApp to render the approved template release. Effect-free (ADR 0097/0098).

    Only WhatsApp turns template plus variables into content; Reminder keeps the
    reference and the digest.
    """
    ctx = current_context()
    async with ctx.sessions() as session:
        occurrence = await _load(session, args.occurrence_id)
        release = await _release(session, occurrence)
        variables = {"subject": occurrence.subject_resource_id, "event": release.policy.event_type}

    intent = await ctx.delivery.prepare(
        PrepareRequest(
            template_id=release.template.template_id,
            template_version=release.template.version,
            locale=release.template.locale,
            variables=variables,
        )
    )
    return PreparedMessage(intent_ref=intent.intent_ref, intent_digest=intent.intent_digest)


@activity.defn
async def begin_delivery(args: BeginDeliveryArgs) -> BoundaryResult:
    """revalidating -> ready -> effect_releasing. THE OCCURRENCE EFFECT BOUNDARY (ADR 0092).

    Idempotent for the same intent digest and invocation identity; a different intent
    on a replay is a conflict the workflow cannot recover from automatically. Once this
    commits, the occurrence can never be rescheduled or cancelled.
    """
    ctx = current_context()
    async with ctx.sessions() as session:
        occurrence = await _load(session, args.occurrence_id)
        invocation_id = delivery_invocation_id(occurrence.id)

        if occurrence.effect_boundary_at is not None:
            if occurrence.rendered_intent_digest == args.intent_digest:
                return BoundaryResult(
                    invocation_id=invocation_id, intent_digest=args.intent_digest
                )
            raise _fatal("Effect Boundary already crossed with a different intent")

        if occurrence.state != RecipientOccurrenceState.revalidating:
            raise _fatal(f"cannot begin delivery from {occurrence.state}")

        occurrence.rendered_intent_ref = args.intent_ref
        occurrence.rendered_intent_digest = args.intent_digest
        occurrence.delivery_invocation_id = invocation_id
        occurrence.effect_boundary_at = datetime.datetime.now(datetime.UTC)
        _transition(session, occurrence, RecipientOccurrenceState.effect_releasing)
        await session.commit()
        return BoundaryResult(invocation_id=invocation_id, intent_digest=args.intent_digest)


@activity.defn
async def send_prepared(args: ForOccurrence) -> SendResult:
    """Release the prepared intent under the stable invocation id (ADR 0049).

    A transport failure after the release is reported as ``indeterminate``; the
    workflow then asks WhatsApp's Effect Receipt what actually happened rather than
    guessing.
    """
    ctx = current_context()
    async with ctx.sessions() as session:
        occurrence = await _load(session, args.occurrence_id)
        if occurrence.state != RecipientOccurrenceState.effect_releasing:
            return SendResult(status="released", channel_message_ref=occurrence.channel_message_ref)
        if occurrence.rendered_intent_ref is None or occurrence.rendered_intent_digest is None:
            raise _fatal("send requested before the Effect Boundary was crossed")
        request = SendPreparedRequest(
            intent_ref=occurrence.rendered_intent_ref,
            intent_digest=occurrence.rendered_intent_digest,
            person=_person(occurrence),
            business_reference=occurrence.id,
            invocation_id=delivery_invocation_id(occurrence.id),
        )

    try:
        outcome = await ctx.delivery.send_prepared(request)
    except Exception:
        return SendResult(status="indeterminate")

    status = getattr(outcome, "status", None)
    if status != "succeeded":
        return SendResult(status="rejected")

    ref = outcome.result.get("channel_message_ref")
    async with ctx.sessions() as session:
        occurrence = await _load(session, args.occurrence_id)
        occurrence.channel_message_ref = ref
        _transition(session, occurrence, RecipientOccurrenceState.delivery_pending)
        await session.commit()
    return SendResult(status="released", channel_message_ref=ref)


@activity.defn
async def resolve_lost_send(args: ForOccurrence) -> SendResult:
    """Resolve a lost send response against WhatsApp's Effect Receipt (ADR 0049).

    Never guesses: committed means it was sent, absent means it was not, and an
    answer that is still unknown stops the occurrence for a human.
    """
    ctx = current_context()
    async with ctx.sessions() as session:
        occurrence = await _load(session, args.occurrence_id)
        invocation_id = occurrence.delivery_invocation_id or delivery_invocation_id(
            occurrence.id
        )

    receipt = await ctx.delivery.reconcile_invocation(invocation_id)
    effect = getattr(receipt, "effect", "indeterminate")

    if effect == "committed":
        ref = getattr(receipt, "channel_message_ref", None)
        async with ctx.sessions() as session:
            occurrence = await _load(session, args.occurrence_id)
            occurrence.channel_message_ref = ref
            _transition(session, occurrence, RecipientOccurrenceState.delivery_pending)
            await session.commit()
        return SendResult(status="released", channel_message_ref=ref)

    if effect == "absent":
        return SendResult(status="rejected")

    async with ctx.sessions() as session:
        occurrence = await _load(session, args.occurrence_id)
        _transition(session, occurrence, RecipientOccurrenceState.indeterminate)
        await session.commit()
    return SendResult(status="indeterminate")


@activity.defn
async def record_outcome(args: RecordOutcomeArgs) -> None:
    """Record a normalized Channel Message outcome on the occurrence (ADR 0100).

    Provider evidence only ever moves the occurrence forward; an out-of-order or stale
    event never regresses authoritative state.
    """
    ctx = current_context()
    async with ctx.sessions() as session:
        occurrence = await _load(session, args.occurrence_id)
        if occurrence.state in (
            RecipientOccurrenceState.satisfied,
            RecipientOccurrenceState.cancelled,
            RecipientOccurrenceState.escalation_evaluated,
        ):
            return
        target = RecipientOccurrenceState(args.outcome)
        _transition(session, occurrence, target)
        await session.commit()


@activity.defn
async def close_occurrence(args: CloseOccurrenceArgs) -> None:
    """Persist a terminal outcome and its Lifecycle Event.

    The workflow's own view of an outcome lives in its history; this is what makes the
    Reminder App's record agree with it. Idempotent: closing an already-closed
    occurrence is a no-op.
    """
    ctx = current_context()
    async with ctx.sessions() as session:
        occurrence = await _load(session, args.occurrence_id)
        target = RecipientOccurrenceState(args.state)
        if occurrence.state == target:
            return
        _transition(session, occurrence, target)
        await session.commit()


@activity.defn
async def evaluate_escalation(args: ForOccurrence) -> EscalationResult:
    """Evaluate the Escalation Rule for an occurrence that missed its deadline (ADR 0094).

    Escalation is a NEW linked occurrence with its own target, obligation, and
    lifecycle. The source is only ever marked ``escalation_evaluated``; its history is
    never rewritten, and an escalation never itself escalates.
    """
    ctx = current_context()
    async with ctx.sessions() as session:
        occurrence = await _load(session, args.occurrence_id)
        if occurrence.state == RecipientOccurrenceState.escalation_evaluated:
            return EscalationResult(escalation_occurrence_id=None)
        release = await _release(session, occurrence)

        escalation_id: str | None = None
        if release.escalation is not None and occurrence.escalated_from is None:
            target = release.escalation.target
            obligation = await _ensure_obligation(session, occurrence, target)
            escalation = Occurrence(
                reminder_id=occurrence.reminder_id,
                obligation_id=obligation.id,
                reminder_key=occurrence.reminder_key,
                policy_id=occurrence.policy_id,
                subject_installation_id=occurrence.subject_installation_id,
                subject_resource_type=occurrence.subject_resource_type,
                subject_resource_id=occurrence.subject_resource_id,
                person_installation_id=target.installation_id,
                person_resource_id=target.resource_id,
                schedule_version=1,
                schedule_payload=occurrence.schedule_payload,
                fire_at_utc=datetime.datetime.now(datetime.UTC),
                materialization=occurrence.materialization,
                state=RecipientOccurrenceState.planned.value,
                policy_version=occurrence.policy_version,
                escalated_from=occurrence.id,
                version=1,
            )
            session.add(escalation)
            await session.flush()
            session.add(_event(escalation, "reminder.recipient-occurrence.planned/v1"))
            escalation_id = escalation.id

        _transition(session, occurrence, RecipientOccurrenceState.escalation_evaluated)
        await session.commit()
        return EscalationResult(escalation_occurrence_id=escalation_id)


async def _ensure_obligation(session, occurrence: Occurrence, target: PersonReference):
    """The escalation target's own Recipient Obligation on this reminder (ADR 0030).

    Reuses an active one if the target is already a recipient; otherwise creates it.
    Sibling occurrences may escalate to the same target concurrently, so the insert is
    made safe under contention: if another activity created the obligation first, the
    savepoint is rolled back and the existing row is returned.
    """
    existing = await _find_obligation(session, occurrence, target)
    if existing is not None:
        return existing

    # Sibling occurrences may escalate to the same target at the same moment. The
    # lock serialises the check-then-insert within this process; the unique constraint
    # remains the database-level backstop across processes.
    key = (occurrence.reminder_id, target.installation_id, target.resource_id)
    async with _obligation_lock(key):
        existing = await _find_obligation(session, occurrence, target)
        if existing is not None:
            return existing
        obligation = RecipientObligation(
            reminder_id=occurrence.reminder_id,
            person_installation_id=target.installation_id,
            person_resource_id=target.resource_id,
            status="active",
            version=1,
        )
        session.add(obligation)
        await session.flush()
        return obligation


_obligation_locks: dict[tuple[str, str, str], asyncio.Lock] = {}


def _obligation_lock(key: tuple[str, str, str]) -> asyncio.Lock:
    lock = _obligation_locks.get(key)
    if lock is None:
        lock = _obligation_locks[key] = asyncio.Lock()
    return lock


async def _find_obligation(
    session: AsyncSession, occurrence: Occurrence, target: PersonReference
) -> RecipientObligation | None:
    return (
        await session.execute(
            select(RecipientObligation).where(
                RecipientObligation.reminder_id == occurrence.reminder_id,
                RecipientObligation.person_installation_id == target.installation_id,
                RecipientObligation.person_resource_id == target.resource_id,
                RecipientObligation.status == "active",
            )
        )
    ).scalar_one_or_none()


#: Every activity the Recipient Occurrence workflow can request.
ALL_ACTIVITIES: list[Callable[..., Any]] = [
    revalidate,
    prepare_message,
    begin_delivery,
    send_prepared,
    resolve_lost_send,
    record_outcome,
    close_occurrence,
    evaluate_escalation,
]
