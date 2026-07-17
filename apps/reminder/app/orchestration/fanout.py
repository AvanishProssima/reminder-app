"""Coordinated fan-out with start-skew measurement (PLAN M6).

A fan-out starts one occurrence workflow per recipient in a batch. The
coordinator starts them *concurrently* and records the wall-clock moment each
workflow actually starts, reporting ``start_skew`` — the spread between the
first and last start. A bounded skew proves the fan-out is coordinated
(concurrent) rather than serially bottlenecked, which matters for time-sensitive
reminders where every recipient should fire near-simultaneously.
"""

from __future__ import annotations

import asyncio
import datetime
import logging
from typing import Any, Protocol

from contracts.v1.orchestration import FanOutBatch, FanOutResult

logger = logging.getLogger(__name__)


class FanoutAdapter(Protocol):
    async def start_occurrence(self, request: Any) -> tuple[Any, datetime.datetime]: ...


async def coordinated_fanout(
    adapter: FanoutAdapter,
    batch: FanOutBatch,
) -> FanOutResult:
    """Start one workflow per request concurrently and measure start-skew.

    Each start is independent and idempotent, so a partial failure never aborts
    the batch (ADR 0030 — siblings never overwrite each other).
    """
    outcomes = await asyncio.gather(
        *(_start_one(adapter, req) for req in batch.requests)
    )

    started_at: list[datetime.datetime] = []
    started = 0
    failed = 0
    for kind, t in outcomes:
        if kind == "ok":
            started += 1
            started_at.append(t)  # type: ignore[arg-type]
        else:
            failed += 1

    return FanOutResult(
        batch_id=batch.batch_id,
        started=started,
        skipped_already_running=0,
        failed=failed,
        started_at=started_at,
        start_skew_ms=_skew_ms(started_at),
    )


async def _start_one(
    adapter: FanoutAdapter, request
) -> tuple[str, datetime.datetime | None]:
    try:
        _, t = await adapter.start_occurrence(request)
        return "ok", t
    except Exception:
        logger.exception(
            "fan-out start failed",
            extra={
                "occurrence_id": request.occurrence.occurrence_id,
            },
        )
        return "failed", None


def _skew_ms(times: list[datetime.datetime]) -> int:
    if not times:
        return 0
    spread = max(times) - min(times)
    return int(spread.total_seconds() * 1000)
