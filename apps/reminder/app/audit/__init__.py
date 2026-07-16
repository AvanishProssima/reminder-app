from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from apps.reminder.app.database.models import OutboxRecord
from contracts.v1.canonical import digest


async def append_outbox(
    session: AsyncSession,
    *,
    aggregate_type: str,
    aggregate_id: str,
    event_type: str,
    payload: dict[str, Any],
    version: int = 1,
) -> OutboxRecord:
    """Stage an outbox row on ``session``.

    The caller commits the session once, atomically with its business rows. If the
    commit fails, neither the business state nor the outbox row persists.
    """
    record = OutboxRecord(
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        event_type=event_type,
        payload_digest=digest(payload),
        version=version,
    )
    session.add(record)
    return record
