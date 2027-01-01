"""A self-contained demo console that makes the reminder lifecycle visible.

Served by the app at ``/demo``. It is a single HTML page with no build step: it polls
the demo API and renders occurrences, their states, the fake WhatsApp "phone", the
Temporal event timeline, and controls for the actions a platform or a user would take.
It exists to demonstrate the system; it owns no business state.
"""

from __future__ import annotations

import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from temporalio.client import Client

from apps.reminder.app.database.models import Occurrence, OutboxRecord
from apps.reminder.app.occurrence import workflow_id_for
from apps.reminder.app.workflows import RecipientOccurrenceWorkflow
from contracts.v1.workflow import AcknowledgeSignal, CancelSignal

router = APIRouter(prefix="/demo", tags=["demo"])

# The demo process shares one fake WhatsApp with the worker so the "phone" can show
# what was sent, and one Temporal client so the controls can signal workflows.
_whatsapp: object | None = None
_temporal: Any | None = None
_client: Client | None = None


def bind_demo(*, whatsapp, temporal) -> None:
    global _whatsapp, _temporal
    _whatsapp, _temporal = whatsapp, temporal


class ActionRequest(BaseModel):
    outcome: str = "delivered"


@router.get("")
async def console() -> object:
    from fastapi.responses import HTMLResponse

    from apps.reminder.demo.page import HTML

    return HTMLResponse(HTML)


@router.get("/state")
async def state(request: Request) -> dict:
    async with request.app.state.sessions() as session:
        from sqlalchemy import select

        occurrences = (await session.execute(select(Occurrence))).scalars().all()
        events = (await session.execute(select(OutboxRecord))).scalars().all()
    by_id = {o.id: o for o in occurrences}
    whatsapp = _whatsapp
    messages = []
    if whatsapp is not None:
        for sent in getattr(whatsapp, "sends", []):
            occurrence = by_id.get(sent.business_reference)
            messages.append(
                {
                    "to": occurrence.person_resource_id if occurrence else "?",
                    "intent": sent.intent_ref.rsplit("/", 1)[-1][:12],
                    "invocation": sent.invocation_id[-8:],
                }
            )
    return {
        "now": datetime.datetime.now(datetime.UTC).isoformat(),
        "occurrences": [
            {
                "id": o.id,
                "person": o.person_resource_id,
                "state": o.state,
                "fire_at": o.fire_at_utc.isoformat() if o.fire_at_utc else None,
                "boundary": o.effect_boundary_at is not None,
                "escalated_from": o.escalated_from,
                "version": o.version,
            }
            for o in occurrences
        ],
        "events": [
            {
                "type": e.event_type.rsplit("/", 2)[-2],
                "at": e.created_at.isoformat(),
                "for": e.aggregate_id,
            }
            for e in sorted(events, key=lambda e: e.created_at)
        ],
        "messages": messages,
    }


@router.post("/occurrences/{occurrence_id}/provider")
async def provider_event(occurrence_id: str, body: ActionRequest, request: Request):
    """Simulate WhatsApp publishing a Channel Message Event for this occurrence."""
    temporal = _temporal
    if temporal is None:
        raise HTTPException(status_code=503, detail="demo not bound to Temporal")
    await temporal.signal_outcome(
        workflow_id_for(occurrence_id), body.outcome, f"evt_demo_{body.outcome}"
    )
    return {"signalled": body.outcome}


@router.post("/occurrences/{occurrence_id}/acknowledge")
async def acknowledge(occurrence_id: str, request: Request):
    temporal = _temporal
    if temporal is None:
        raise HTTPException(status_code=503, detail="demo not bound to Temporal")
    if _client is None:
        raise HTTPException(status_code=503, detail="demo not bound to Temporal")
    handle = _client.get_workflow_handle(workflow_id_for(occurrence_id))
    await handle.signal(
        RecipientOccurrenceWorkflow.acknowledge,
        AcknowledgeSignal(acknowledged_at=datetime.datetime.now(datetime.UTC)),
    )
    return {"signalled": "acknowledge"}


@router.post("/occurrences/{occurrence_id}/cancel")
async def cancel(occurrence_id: str, request: Request):
    if _client is None:
        raise HTTPException(status_code=503, detail="demo not bound to Temporal")
    handle = _client.get_workflow_handle(workflow_id_for(occurrence_id))
    await handle.signal(
        RecipientOccurrenceWorkflow.cancel_occurrence, CancelSignal()
    )
    return {"signalled": "cancel"}


def bind_client(client: Client) -> None:
    global _client
    _client = client
