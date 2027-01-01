"""Review-driven additions: deterministic replay, indeterminate halt, and the fence.

The M6 exit gate asks for a Temporal-replay case: the history of a completed run must
replay through the workflow definition with no nondeterminism. The indeterminate case
(ADR 0049) must stop the occurrence for a human instead of relabelling it `failed`.
The transition engine's fence is also exercised directly: a post-boundary cancel is
fatal, and stale provider evidence never regresses state (ADR 0092/0100).
"""

from __future__ import annotations

from temporalio.testing import ActivityEnvironment
from temporalio.worker import Replayer

from apps.reminder.app.workflows import RecipientOccurrenceWorkflow
from apps.reminder.app.workflows import activities as A

from .test_workflow import Harness, _seeded_and_started, env, harness  # noqa: F401


async def test_completed_history_replays_without_nondeterminism(harness: Harness) -> None:
    """Temporal replay exit gate: a finished run replays cleanly (ADR 0027)."""
    occurrence = await _seeded_and_started(harness)
    await harness.fire(occurrence.id)
    await harness.acknowledge(occurrence.id)
    await harness.settle()
    assert await harness.outcome(occurrence.id) == "satisfied"

    history = await harness.handles[occurrence.id].fetch_history()
    # Raises on nondeterminism; a clean replay proves the workflow can resume after
    # a process death anywhere along the path just executed.
    await Replayer(workflows=[RecipientOccurrenceWorkflow]).replay_workflow(history)


async def test_an_unresolvable_send_stops_as_indeterminate_never_failed(harness: Harness) -> None:
    """ADR 0049: an indeterminate outcome stops the occurrence; it is never `failed`."""
    harness.whatsapp.on_send(harness.whatsapp.release_without_response)
    harness.whatsapp.unresolvable = True
    occurrence = await _seeded_and_started(harness)

    await harness.skip_to_fire(occurrence.id)
    await harness.settle()

    assert await harness.outcome(occurrence.id) == "indeterminate"
    stored = await harness.stored(occurrence.id)
    assert stored.state == "indeterminate"
    # Nobody can prove the send's outcome, so no message reference is recorded:
    # Reminder does not claim what the Effect Receipt does not assert (ADR 0049).
    assert stored.channel_message_ref is None
    assert len(harness.whatsapp.sends) == 1  # released exactly once, never re-sent


async def test_post_boundary_cancel_is_fatal(harness: Harness) -> None:
    """The fence lives in the persistence layer, not only in workflow control flow."""
    occurrence = await _seeded_and_started(harness)
    await harness.fire(occurrence.id)  # the Effect Boundary is crossed here

    stored = await harness.stored(occurrence.id)
    env = ActivityEnvironment()
    try:
        await env.run(
            A.close_occurrence, A.CloseOccurrenceArgs(occurrence_id=stored.id, state="cancelled")
        )
        refused = False
    except Exception:
        refused = True
    assert refused  # a send cannot be undone by policy after the boundary (ADR 0092)


async def test_stale_provider_evidence_is_ignored_not_applied(harness: Harness) -> None:
    """Evidence only advances: read, then a late accepted/delivered, never rewinds."""
    occurrence = await _seeded_and_started(harness)
    await harness.fire(occurrence.id)
    stored = await harness.stored(occurrence.id)
    assert stored.state == "delivery_pending"

    env = ActivityEnvironment()
    await env.run(A.record_outcome, A.RecordOutcomeArgs(occurrence_id=stored.id, outcome="read"))
    await env.run(
        A.record_outcome, A.RecordOutcomeArgs(occurrence_id=stored.id, outcome="provider_accepted")
    )  # arrives late: read has already been reached
    await env.run(
        A.record_outcome, A.RecordOutcomeArgs(occurrence_id=stored.id, outcome="delivered")
    )  # a regression attempt

    assert (await harness.stored(occurrence.id)).state == "read"


async def test_revalidation_carries_the_policy_window(harness: Harness) -> None:
    """The escalation clock is the registered policy's, not a default (ADR 0094)."""
    occurrence = await _seeded_and_started(harness)
    result = await ActivityEnvironment().run(
        A.revalidate, A.ForOccurrence(occurrence_id=occurrence.id)
    )
    assert result.decision == "send"
    assert result.acknowledgement_window_seconds == 48 * 3600
