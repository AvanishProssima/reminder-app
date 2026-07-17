"""Temporal orchestration for Recipient Occurrences (PLAN M6, ADR 0027).

One Temporal workflow per Recipient Occurrence, driven through a Consumer-style
Orchestration Adapter (Work Outbox -> idempotent workflow start under a stable
id). The pure occurrence FSM is reused inside the workflow; the Effect Boundary
is crossed in workflow state before the channel send activity is awaited.
"""

from __future__ import annotations

from apps.reminder.app.orchestration.adapter import OrchestrationAdapter
from apps.reminder.app.orchestration.projection import SqlWorkflowProjector
from apps.reminder.app.orchestration.provider import (
    ChannelProvider,
    FakeChannelProvider,
    FakeRevalidator,
    Revalidator,
)
from apps.reminder.app.orchestration.workflow import (
    TASK_QUEUE,
    OccurrenceActivities,
    OccurrenceInput,
    RecipientOccurrenceWorkflow,
)

__all__ = [
    "ChannelProvider",
    "FakeChannelProvider",
    "FakeRevalidator",
    "OccurrenceActivities",
    "OccurrenceInput",
    "OrchestrationAdapter",
    "Revalidator",
    "RecipientOccurrenceWorkflow",
    "SqlWorkflowProjector",
    "TASK_QUEUE",
]
