"""Capability routes declared by the App Manifest.

Every route is guarded by the Invocation Token: the audience must be this App's, the
token must be live, and its ``capability_id`` must match the route it opens. The
handler does the work in one transaction and returns typed outcomes; no raw secret,
address, or payload is ever echoed.
"""

from __future__ import annotations

import datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from apps.reminder.app.acknowledgement import acknowledge
from apps.reminder.app.catalog import POLICY_RELEASES
from apps.reminder.app.database.models import Occurrence
from apps.reminder.app.governance import assert_access_allowed
from apps.reminder.app.policies import (
    PolicyReleaseConflict,
    get_release,
    register_release,
)
from apps.reminder.app.scheduling import (
    PlanDigestMismatch,
    PlanEvidenceMismatch,
    reconcile_plan,
)
from apps.reminder.app.sdk import TokenError, decode_invocation_claims
from contracts.v1.acknowledgement import (
    AcknowledgementIdentityProof,
    ExplicitAcknowledgementAction,
)
from contracts.v1.evidence import EvaluationEvidenceBundle
from contracts.v1.identifiers import ResourceReference
from contracts.v1.plan import DesiredReminderPlan
from contracts.v1.policy_release import ReminderPolicyRelease

router = APIRouter(prefix="/v1")


# -- token guard -----------------------------------------------------------------


def _claims(request: Request) -> dict:
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="missing invocation token")
    try:
        return decode_invocation_claims(header.removeprefix("Bearer ").strip()).model_dump()
    except TokenError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc


def require_capability(capability_id: str):
    """A route dependency that admits only a live token for exactly this capability."""

    def _guard(request: Request) -> dict:
        claims = _claims(request)
        if claims["capability_id"] != capability_id:
            raise HTTPException(status_code=403, detail="token is not for this capability")
        return claims

    return _guard


# -- request and response bodies ----------------------------------------------------


class ReconcileRequest(BaseModel):
    plan: DesiredReminderPlan
    evidence: EvaluationEvidenceBundle


class OccurrenceView(BaseModel):
    id: str
    reminder_key: str
    state: str
    fire_at_utc: str | None
    schedule_version: int
    effect_boundary_at: str | None
    channel_message_ref: str | None


class ReconcileResponse(BaseModel):
    policy_id: str
    plan_digest: str
    created: int
    updated: int
    unchanged: int
    cancelled: int
    occurrences: list[OccurrenceView]


class AcknowledgeRequest(BaseModel):
    action: ExplicitAcknowledgementAction
    proof: AcknowledgementIdentityProof


# -- routes ------------------------------------------------------------------------------


@router.post(
    "/policies",
    status_code=201,
    dependencies=[Depends(require_capability("reminder.policy.register/v1"))],
)
async def register_policy_release(
    release: ReminderPolicyRelease, request: Request, response: Response
):
    async with request.app.state.sessions() as session:
        already = await get_release(session, release.policy.policy_id, release.policy.version)
        try:
            await register_release(session, release)
        except PolicyReleaseConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await session.commit()
    if already is not None:
        response.status_code = 200  # an exact replay is not a second registration
    return {"policy_id": release.policy.policy_id, "version": release.policy.version}


@router.get(
    "/policies/{policy_id}/{version}",
    dependencies=[Depends(require_capability("reminder.policy.get/v1"))],
)
async def read_policy_release(policy_id: str, version: int, request: Request):
    # Governance first: a withdrawn or held policy fails closed (M8 line).
    async with request.app.state.sessions() as session:
        await assert_access_allowed(
            session,
            ResourceReference(
                installation_id="install-1",
                resource_type="reminder.policy/v1",
                resource_id=policy_id,
            ),
        )
        row = await get_release(session, policy_id, version)
    if row is not None:
        return {"policy_id": policy_id, "version": version, "policy": row.payload["policy"]}
    # fall back to the M8 built-in catalog when this release was never registered here
    for release in POLICY_RELEASES:
        if release.policy_id == policy_id and release.release_version == version:
            return {
                "policy_id": policy_id,
                "version": version,
                "policy_id_only_shape": release,
            }
    raise HTTPException(status_code=404, detail="no such policy release")


@router.post("/reconcile", dependencies=[Depends(require_capability("reminder.reconcile/v1"))])
async def reconcile(body: ReconcileRequest, request: Request) -> ReconcileResponse:
    async with request.app.state.sessions() as session:
        try:
            outcome, occurrences = await reconcile_plan(session, body.plan, body.evidence)
        except (PlanDigestMismatch, PlanEvidenceMismatch) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        await session.commit()
    return ReconcileResponse(
        policy_id=outcome.policy_id,
        plan_digest=outcome.plan_digest,
        created=outcome.created,
        updated=outcome.updated,
        unchanged=outcome.unchanged,
        cancelled=outcome.cancelled,
        occurrences=[_view(o) for o in occurrences],
    )


@router.get(
    "/occurrences/{occurrence_id}",
    dependencies=[Depends(require_capability("reminder.recipient-occurrence.get/v1"))],
)
async def read_occurrence(occurrence_id: str, request: Request) -> OccurrenceView:
    async with request.app.state.sessions() as session:
        occurrence = await session.get(Occurrence, occurrence_id)
    if occurrence is None:
        raise HTTPException(status_code=404, detail="no such occurrence")
    return _view(occurrence)


@router.post(
    "/occurrences/{occurrence_id}/acknowledge",
    dependencies=[Depends(require_capability("reminder.recipient-occurrence.acknowledge/v1"))],
)
async def acknowledge_occurrence(occurrence_id: str, body: AcknowledgeRequest, request: Request):
    signaler = getattr(request.app.state, "workflow_signaler", None)
    async with request.app.state.sessions() as session:
        now = datetime.datetime.now(datetime.UTC)
        result = await acknowledge(session, body.action, body.proof, now=now)
        await session.commit()
    # The ledger is authoritative; the signal only tells the waiting workflow that
    # its Completion Criterion is met. Without a bound worker, the workflow still
    # ends by escalation when its window closes.
    if result.satisfied and signaler is not None:
        from apps.reminder.app.occurrence import workflow_id_for

        await signaler.signal_acknowledged(workflow_id_for(occurrence_id))
    return result


def _view(occurrence: Occurrence) -> OccurrenceView:
    return OccurrenceView(
        id=occurrence.id,
        reminder_key=occurrence.reminder_key,
        state=occurrence.state,
        fire_at_utc=occurrence.fire_at_utc.isoformat() if occurrence.fire_at_utc else None,
        schedule_version=occurrence.schedule_version,
        effect_boundary_at=occurrence.effect_boundary_at.isoformat()
        if occurrence.effect_boundary_at
        else None,
        channel_message_ref=occurrence.channel_message_ref,
    )
