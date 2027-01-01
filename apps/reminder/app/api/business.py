"""Authenticated Reminder capability handlers."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.reminder.app import acknowledgement
from apps.reminder.app.catalog import AUTOMATION_BINDINGS, POLICY_RELEASES
from apps.reminder.app.channel_event_intake import ChannelEventIntake
from apps.reminder.app.database.models import (
    InvocationFenceRecord,
    RecipientOccurrenceRecord,
    Reminder,
)
from apps.reminder.app.evaluator import evaluate
from apps.reminder.app.governance import assert_access_allowed
from apps.reminder.app.observability.metrics import (
    ACKNOWLEDGEMENT_RESULTS,
    EVIDENCE_DEFICIENCIES,
    RECONCILIATION_OUTCOMES,
)
from apps.reminder.app.occurrence_service import _target
from apps.reminder.app.reconcile import reconcile
from apps.reminder.app.sdk import InvocationClaims, TokenError, decode_invocation_claims
from contracts.v1.api import (
    AcknowledgementRequest,
    AutomationInvocationRequest,
    ChannelEventRequest,
    EvaluateRequest,
    ReconcileRequest,
)
from contracts.v1.canonical import digest
from contracts.v1.identifiers import ResourceReference

router = APIRouter(prefix="/v1", tags=["capabilities"])


async def session_for(request: Request) -> AsyncIterator[AsyncSession]:
    factory = getattr(request.app.state, "session_factory", None)
    if factory is None:
        raise HTTPException(status_code=503, detail={"code": "dependency_unavailable"})
    async with factory() as session:
        yield session


def capability(required: str) -> Callable[..., Awaitable[InvocationClaims]]:
    async def authorize(
        authorization: Annotated[str, Header()] = "",
    ) -> InvocationClaims:
        if not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail={"code": "missing_invocation_token"})
        try:
            claims = decode_invocation_claims(authorization.removeprefix("Bearer "))
        except TokenError as exc:
            raise HTTPException(
                status_code=401, detail={"code": "invalid_invocation_token"}
            ) from exc
        if claims.capability_id != required:
            raise HTTPException(status_code=403, detail={"code": "capability_denied"})
        return claims

    return authorize


SessionDep = Annotated[AsyncSession, Depends(session_for)]
InvocationHeader = Annotated[str, Header()]
EvaluateClaims = Annotated[InvocationClaims, Depends(capability("reminder.evaluate/v1"))]
ReconcileClaims = Annotated[InvocationClaims, Depends(capability("reminder.reconcile/v1"))]
PolicyClaims = Annotated[InvocationClaims, Depends(capability("reminder.policy.get/v1"))]
OccurrenceClaims = Annotated[
    InvocationClaims, Depends(capability("reminder.recipient-occurrence.get/v1"))
]
AcknowledgementClaims = Annotated[
    InvocationClaims, Depends(capability("reminder.acknowledge/v1"))
]
AutomationClaims = Annotated[
    InvocationClaims, Depends(capability("reminder.automation.invoke/v1"))
]
EventClaims = Annotated[InvocationClaims, Depends(capability("reminder.event.consume/v1"))]


async def _fence(
    session: AsyncSession,
    claims: InvocationClaims,
    invocation_id: str,
    payload: object,
) -> bool:
    request_digest = digest(payload)
    existing = (
        await session.execute(
            select(InvocationFenceRecord).where(
                InvocationFenceRecord.invocation_id == invocation_id
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        if (
            existing.request_digest != request_digest
            or existing.installation_id != claims.installation_id
            or existing.capability_id != claims.capability_id
        ):
            raise HTTPException(status_code=409, detail={"code": "invocation_conflict"})
        return True
    session.add(
        InvocationFenceRecord(
            invocation_id=invocation_id,
            installation_id=claims.installation_id,
            capability_id=claims.capability_id,
            request_digest=request_digest,
        )
    )
    return False


def _release(policy_id: str, version: int):
    for release in POLICY_RELEASES:
        if release.policy_id == policy_id and release.release_version == version:
            return release
    raise HTTPException(status_code=404, detail={"code": "policy_not_found"})


@router.post("/evaluate")
async def evaluate_handler(
    body: EvaluateRequest,
    session: SessionDep,
    claims: EvaluateClaims,
):
    for subject in body.evidence.subjects:
        await assert_access_allowed(
            session,
            ResourceReference(
                installation_id=subject.installation_id,
                resource_type=subject.resource_type,
                resource_id=subject.resource_id,
            ),
        )
    result = evaluate(
        _release(body.policy_id, body.release_version).evaluator_policy, body.evidence
    )
    _ = claims
    for deficiency in result.deficiencies:
        EVIDENCE_DEFICIENCIES.labels(code=deficiency.code).inc()
    return result


@router.post("/reconcile")
async def reconcile_handler(
    body: ReconcileRequest,
    x_invocation_id: InvocationHeader,
    session: SessionDep,
    claims: ReconcileClaims,
):
    replay = await _fence(session, claims, x_invocation_id, body.model_dump(mode="json"))
    for desired in body.plan.desired:
        await assert_access_allowed(session, desired.subject)
    outcome = await reconcile(session, body.plan)
    if not replay:
        await session.commit()
    for action in outcome.outcomes:
        RECONCILIATION_OUTCOMES.labels(action=action.action).inc()
    return outcome


@router.get("/policies/{policy_id}/{release_version}")
async def policy_handler(
    policy_id: str,
    release_version: int,
    session: SessionDep,
    claims: PolicyClaims,
):
    await assert_access_allowed(
        session,
        ResourceReference(
            installation_id=claims.installation_id,
            resource_type="reminder.policy/v1",
            resource_id=policy_id,
        ),
    )
    return _release(policy_id, release_version)


@router.get("/occurrences/{occurrence_id}")
async def occurrence_handler(
    occurrence_id: str,
    session: SessionDep,
    claims: OccurrenceClaims,
):
    _ = claims
    row = (
        await session.execute(
            select(RecipientOccurrenceRecord).where(
                RecipientOccurrenceRecord.occurrence_id == occurrence_id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "occurrence_not_found"})
    reminder = await session.get(Reminder, row.reminder_id)
    assert reminder is not None
    await assert_access_allowed(session, _target(reminder))
    return {
        "occurrence_id": row.occurrence_id,
        "state": row.state,
        "version": int(row.version),
        "fire_at_utc": row.fire_at_utc,
        "terminal_at": row.terminal_at,
    }


@router.post("/acknowledgements")
async def acknowledgement_handler(
    body: AcknowledgementRequest,
    request: Request,
    x_invocation_id: InvocationHeader,
    session: SessionDep,
    claims: AcknowledgementClaims,
):
    replay = await _fence(session, claims, x_invocation_id, body.model_dump(mode="json"))
    if replay:
        await session.rollback()
    store = getattr(request.app.state, "evidence_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail={"code": "dependency_unavailable"})
    result = await acknowledgement.acknowledge(
        session,
        body.action,
        body.identity_proof,
        now=body.logical_time,
        evidence_store=store,
    )
    await session.commit()
    ACKNOWLEDGEMENT_RESULTS.labels(status=result.status).inc()
    return result


@router.post("/automations/invoke")
async def automation_handler(
    body: AutomationInvocationRequest,
    request: Request,
    session: SessionDep,
    claims: AutomationClaims,
):
    await _fence(session, claims, body.invocation_id, body.model_dump(mode="json"))
    await assert_access_allowed(session, body.subject)
    coordinator = getattr(request.app.state, "automation_coordinator", None)
    if coordinator is None:
        raise HTTPException(status_code=503, detail={"code": "dependency_unavailable"})
    release = _release(body.policy_id, body.release_version)
    binding = next(
        (item for item in AUTOMATION_BINDINGS if item.binding_id == body.binding_id), None
    )
    if binding is None:
        raise HTTPException(status_code=404, detail={"code": "binding_not_found"})
    if body.trigger == "scheduled":
        outcome = await coordinator.invoke_scheduled(
            session,
            invocation_id=body.invocation_id,
            release=release,
            binding=binding,
            subject=body.subject,
            logical_time=body.logical_time,
        )
    else:
        if body.minimum_source_version is None:
            raise HTTPException(status_code=422, detail={"code": "source_version_required"})
        outcome = await coordinator.invoke_event(
            session,
            invocation_id=body.invocation_id,
            release=release,
            binding=binding,
            subject=body.subject,
            logical_time=body.logical_time,
            minimum_source_version=body.minimum_source_version,
        )
    await session.commit()
    return outcome


@router.post("/events/channel")
async def channel_event_handler(
    body: ChannelEventRequest,
    request: Request,
    claims: EventClaims,
):
    _ = claims
    intake = ChannelEventIntake(request.app.state.session_factory, request.app.state.evidence_store)
    return {
        "status": await intake.consume(
            body.delivery, body.event, logical_time=body.logical_time
        )
    }


@router.get("/manifest")
async def manifest_handler():
    from apps.reminder.app.manifest import REMINDER_MANIFEST

    return REMINDER_MANIFEST
