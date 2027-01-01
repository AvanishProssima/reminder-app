"""Orchestration Adapter — a Consumer that bridges the Work Outbox to Temporal.

Two responsibilities (ADR 0027 / PLAN M6):

* **enqueue** — a Work Outbox row is staged on the caller's DB session and
  committed atomically with the business state that created the occurrence, so a
  crash between "occurrence planned" and "workflow started" never loses the
  start command.
* **drain** — pending rows are delivered to Temporal exactly-once per occurrence
  under a stable workflow id; an already-running workflow is a success, not an
  error, so duplicate deliveries are idempotent.

The adapter holds no business truth of its own — it is pure plumbing between the
Reminder-owned Work Outbox and the Temporal workflow service.
"""

from __future__ import annotations

import datetime
import logging

from sqlalchemy import case, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio.client import Client, WorkflowHandle
from temporalio.exceptions import WorkflowAlreadyStartedError

from apps.reminder.app.database.models import WorkOutboxRecord
from apps.reminder.app.dependencies import EvidenceStore, request_fingerprint
from apps.reminder.app.orchestration.workflow import (
    TASK_QUEUE,
    OccurrenceInput,
    RecipientOccurrenceWorkflow,
)
from contracts.v1.canonical import digest
from contracts.v1.dependencies import EvidenceStoreGetRequest, EvidenceStorePutRequest
from contracts.v1.orchestration import (
    SignalOccurrenceRequest,
    StartOccurrenceRequest,
    workflow_id_for,
)

logger = logging.getLogger(__name__)

START = "start"
SIGNAL = "signal"

class WorkPayloadUnavailable(RuntimeError):
    """A durable command body cannot currently be safely reconstructed."""


async def _store_request(
    request: StartOccurrenceRequest | SignalOccurrenceRequest, evidence_store: EvidenceStore
) -> str:
    payload = request.model_dump(mode="json")
    expected = digest(payload)
    if isinstance(request, StartOccurrenceRequest):
        identity = f"start:{request.occurrence.occurrence_id}"
    else:
        identity = f"signal:{request.command_id}"
    request_id = f"work:{identity}:{expected}"
    values: dict[str, object] = {"request_id": request_id, "payload": payload}
    result = await evidence_store.put(
        EvidenceStorePutRequest(
            request_id=request_id,
            request_fingerprint=request_fingerprint(values),
            payload=payload,
        )
    )
    if result.failure is not None:
        raise WorkPayloadUnavailable(result.failure.reason)
    if result.artifact is None or result.artifact.evidence_digest != expected:
        raise WorkPayloadUnavailable("stored work payload digest mismatch")
    return expected


async def enqueue_start(
    session: AsyncSession,
    request: StartOccurrenceRequest,
    evidence_store: EvidenceStore,
) -> None:
    """Stage an idempotent start command on ``session`` (caller commits).

    The unique constraint over ``(occurrence_id, command_type)`` makes a
    duplicate enqueue a no-op rather than a second workflow start.
    """
    occurrence_id = request.occurrence.occurrence_id
    payload_digest = await _store_request(request, evidence_store)
    existing = await session.execute(
        select(WorkOutboxRecord).where(
            WorkOutboxRecord.occurrence_id == occurrence_id,
            WorkOutboxRecord.command_type == START,
        )
    )
    existing_row = existing.scalar_one_or_none()
    if existing_row is not None:
        if existing_row.payload_digest != payload_digest:
            raise ValueError("conflicting duplicate start command")
        return

    session.add(
        WorkOutboxRecord(
            occurrence_id=occurrence_id,
            command_id=f"start:{occurrence_id}",
            command_type=START,
            payload_digest=payload_digest,
            status="pending",
            attempts=0,
            version=1,
        )
    )


async def enqueue_signal(
    session: AsyncSession,
    request: SignalOccurrenceRequest,
    evidence_store: EvidenceStore,
) -> None:
    """Stage one durable signal; exact command replay is a no-op."""
    payload_digest = await _store_request(request, evidence_store)
    row = (
        await session.execute(
            select(WorkOutboxRecord).where(
                WorkOutboxRecord.command_id == request.command_id
            )
        )
    ).scalar_one_or_none()
    if row is not None:
        if row.payload_digest != payload_digest:
            raise ValueError("conflicting duplicate signal command")
        return
    session.add(
        WorkOutboxRecord(
            occurrence_id=request.occurrence_id,
            command_id=request.command_id,
            command_type=SIGNAL,
            payload_digest=payload_digest,
            status="pending",
            attempts=0,
            version=1,
        )
    )


async def replace_pending_start(
    session: AsyncSession,
    request: StartOccurrenceRequest,
    evidence_store: EvidenceStore,
) -> None:
    """Explicitly replace a not-yet-delivered start after a legal reschedule."""
    payload_digest = await _store_request(request, evidence_store)
    row = (
        await session.execute(
            select(WorkOutboxRecord).where(
                WorkOutboxRecord.occurrence_id == request.occurrence.occurrence_id,
                WorkOutboxRecord.command_type == START,
            )
        )
    ).scalar_one()
    if row.status != "pending":
        raise ValueError("cannot replace a start command that is no longer pending")
    row.payload_digest = payload_digest
    row.version += 1


def to_workflow_input(request: StartOccurrenceRequest) -> OccurrenceInput:
    """Convert the Pydantic request into a Temporal-serializable dataclass input."""
    occ = request.occurrence
    fire_at = request.fire_at_utc
    if fire_at.tzinfo is None:
        fire_at = fire_at.replace(tzinfo=datetime.UTC)
    deadline = request.deadline_utc
    if deadline is not None and deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=datetime.UTC)
    return OccurrenceInput(
        occurrence_id=occ.occurrence_id,
        reminder_key=occ.reminder_key,
        obligation_id=occ.obligation_id,
        subject=occ.subject.model_dump(mode="json"),
        recipient=occ.recipient.model_dump(mode="json"),
        schedule=occ.schedule.model_dump(mode="json"),
        fire_at_utc=fire_at.isoformat(),
        provenance=request.provenance.model_dump(mode="json"),
        completion_criterion=request.completion_criterion,
        deadline_utc=deadline.isoformat() if deadline else None,
    )


class OrchestrationAdapter:
    """Drains the Work Outbox into Temporal, one stable-id workflow per occurrence."""

    def __init__(
        self,
        client: Client,
        session_factory: async_sessionmaker[AsyncSession],
        evidence_store: EvidenceStore,
    ) -> None:
        self.client = client
        self.session_factory = session_factory
        self.evidence_store = evidence_store

    async def start_occurrence(
        self, request: StartOccurrenceRequest
    ) -> tuple[WorkflowHandle, datetime.datetime]:
        """Start (or re-attach to) the workflow for one occurrence.

        Returns ``(handle, started_at)``. ``started_at`` is the wall-clock moment
        the workflow was started or re-observed, used by the fan-out coordinator
        to measure start-skew. An already-started workflow is returned, not
        raised — duplicate starts must be idempotent.
        """
        wf_id = workflow_id_for(request.occurrence.occurrence_id)
        started_at = datetime.datetime.now(datetime.UTC)
        try:
            handle = await self.client.start_workflow(
                RecipientOccurrenceWorkflow.run,
                to_workflow_input(request),
                id=wf_id,
                task_queue=TASK_QUEUE,
            )
            return handle, started_at
        except WorkflowAlreadyStartedError:
            handle = self.client.get_workflow_handle(wf_id)
            return handle, started_at

    async def drain_once(self, batch_limit: int = 100) -> int:
        """Deliver pending start and signal commands to Temporal.

        Each delivery is independent: a failure marks that row ``failed`` and
        increments its attempt counter without aborting the batch. Returns the
        number of rows delivered (newly started or already running).
        """
        delivered = 0
        async with self.session_factory() as session:
            rows = (
                await session.execute(
                    select(WorkOutboxRecord)
                    .where(
                        WorkOutboxRecord.status == "pending",
                    )
                    .order_by(
                        WorkOutboxRecord.created_at,
                        case((WorkOutboxRecord.command_type == START, 0), else_=1),
                    )
                    .limit(batch_limit)
                )
            ).scalars().all()

            for row in rows:
                try:
                    if row.command_type == START:
                        start_request = await self._reconstruct_start(session, row)
                        await self.start_occurrence(start_request)
                    elif row.command_type == SIGNAL:
                        signal_request = await self._reconstruct_signal(row)
                        await self._signal(signal_request)
                    else:
                        raise WorkPayloadUnavailable("unknown work command type")
                    await self._mark(row.id, "delivered", session)
                    delivered += 1
                except Exception:
                    logger.exception(
                        "work_outbox delivery failed",
                        extra={"occurrence_id": row.occurrence_id},
                    )
                    await self._mark(row.id, "pending", session, increment_attempt=True)
            await session.commit()
        return delivered

    async def _reconstruct_start(
        self, session: AsyncSession, row: WorkOutboxRecord
    ) -> StartOccurrenceRequest:
        """Read and verify the canonical command body from the Evidence Store."""
        request_id = f"work:get:{row.payload_digest}"
        values: dict[str, object] = {
            "request_id": request_id,
            "evidence_digest": row.payload_digest,
        }
        result = await self.evidence_store.get(
            EvidenceStoreGetRequest(
                request_id=request_id,
                request_fingerprint=request_fingerprint(values),
                evidence_digest=row.payload_digest,
            )
        )
        if result.failure is not None:
            raise WorkPayloadUnavailable(result.failure.reason)
        if result.payload is None or result.artifact is None:
            raise WorkPayloadUnavailable("work payload missing")
        if (
            result.artifact.evidence_digest != row.payload_digest
            or digest(result.payload) != row.payload_digest
        ):
            raise WorkPayloadUnavailable("work payload digest mismatch")
        try:
            request = StartOccurrenceRequest.model_validate(result.payload)
        except Exception as exc:
            raise WorkPayloadUnavailable("work payload is invalid") from exc
        if request.occurrence.occurrence_id != row.occurrence_id:
            raise WorkPayloadUnavailable("work payload occurrence mismatch")
        await session.refresh(row)
        return request

    async def _reconstruct_signal(
        self, row: WorkOutboxRecord
    ) -> SignalOccurrenceRequest:
        payload = await self._read_payload(row)
        try:
            request = SignalOccurrenceRequest.model_validate(payload)
        except Exception as exc:
            raise WorkPayloadUnavailable("work payload is invalid") from exc
        if request.occurrence_id != row.occurrence_id or request.command_id != row.command_id:
            raise WorkPayloadUnavailable("work payload identity mismatch")
        return request

    async def _read_payload(self, row: WorkOutboxRecord) -> dict[str, object]:
        request_id = f"work:get:{row.payload_digest}"
        values: dict[str, object] = {
            "request_id": request_id,
            "evidence_digest": row.payload_digest,
        }
        result = await self.evidence_store.get(
            EvidenceStoreGetRequest(
                request_id=request_id,
                request_fingerprint=request_fingerprint(values),
                evidence_digest=row.payload_digest,
            )
        )
        if result.failure is not None:
            raise WorkPayloadUnavailable(result.failure.reason)
        if result.payload is None or result.artifact is None:
            raise WorkPayloadUnavailable("work payload missing")
        if (
            result.artifact.evidence_digest != row.payload_digest
            or digest(result.payload) != row.payload_digest
        ):
            raise WorkPayloadUnavailable("work payload digest mismatch")
        return dict(result.payload)

    async def _signal(self, request: SignalOccurrenceRequest) -> None:
        handle = self.client.get_workflow_handle(workflow_id_for(request.occurrence_id))
        if request.signal == "channel_event":
            payload = dict(request.payload)
            payload["provider_message_ref"] = payload.pop("provider_ref", "")
            await handle.signal("channel_event", payload)
        else:
            await handle.signal(request.signal)

    async def enqueue_and_start(
        self, request: StartOccurrenceRequest
    ) -> tuple[WorkflowHandle, datetime.datetime]:
        """Enqueue + immediately deliver one start (durable + synchronous).

        Combines the outbox guarantee with direct delivery for callers that need
        the started handle right away (e.g. the fan-out coordinator). The payload
        is stored first so a new adapter process can redeliver it.
        """
        async with self.session_factory() as session:
            await enqueue_start(session, request, self.evidence_store)
            await session.commit()
        try:
            handle, started_at = await self.start_occurrence(request)
            async with self.session_factory() as session:
                await self._mark_for_occurrence(
                    request.occurrence.occurrence_id, "delivered", session
                )
                await session.commit()
            return handle, started_at
        except Exception:
            async with self.session_factory() as session:
                await self._mark_for_occurrence(
                    request.occurrence.occurrence_id, "pending", session,
                    increment_attempt=True,
                )
                await session.commit()
            raise

    async def is_running(self, occurrence_id: str) -> bool:
        handle = self.client.get_workflow_handle(workflow_id_for(occurrence_id))
        try:
            desc = await handle.describe()
        except Exception:
            return False
        return desc.status is not None and desc.status.name == "RUNNING"

    async def _mark(
        self,
        row_id: str,
        status: str,
        session: AsyncSession,
        *,
        increment_attempt: bool = False,
    ) -> None:
        values: dict[str, object] = {"status": status}
        if increment_attempt:
            values["attempts"] = WorkOutboxRecord.attempts + 1
        await session.execute(
            update(WorkOutboxRecord).where(WorkOutboxRecord.id == row_id).values(**values)
        )

    async def _mark_for_occurrence(
        self,
        occurrence_id: str,
        status: str,
        session: AsyncSession,
        *,
        increment_attempt: bool = False,
    ) -> None:
        values: dict[str, object] = {"status": status}
        if increment_attempt:
            values["attempts"] = WorkOutboxRecord.attempts + 1
        await session.execute(
            update(WorkOutboxRecord)
            .where(
                WorkOutboxRecord.occurrence_id == occurrence_id,
                WorkOutboxRecord.command_type == START,
            )
            .values(**values)
        )
