"""App seams the Recipient Occurrence workflow drives through activities (ADR 0029/0080).

These are the *consumed* interfaces (ERP live-revalidation and the WhatsApp
channel). The Reminder App never imports the neighbor App internals, opens its
database, or sees raw addresses — it calls these abstract seams, backed by a
real client in production and a deterministic fake in tests.

Both seams are injected into the activity implementation; the workflow itself
only ever sees activity results, so its code stays pure and replay-safe.
"""

from __future__ import annotations

import datetime
from abc import ABC, abstractmethod

from contracts.v1.canonical import digest
from contracts.v1.channel import (
    ChannelOutcome,
    EffectReceipt,
    PreparedSendRequest,
    RenderedMessageIntent,
)
from contracts.v1.identifiers import PersonReference, ResourceReference
from contracts.v1.plan import ScheduleIntent


class Revalidator(ABC):
    """ERP live-revalidation seam (ADR 0080).

    Right before the Effect Boundary the workflow re-checks that the subject
    still warrants the reminder (it has not been suppressed/cancelled upstream
    or changed in a way that invalidates the schedule). Returns references +
    versions only — never operational ERP truth copied into reminder state.
    """

    @abstractmethod
    async def revalidate(
        self,
        subject: ResourceReference,
        schedule: ScheduleIntent,
        fire_at_utc: datetime.datetime,
    ) -> bool:
        """Return True if the reminder should still fire for this subject."""


class ChannelProvider(ABC):
    """WhatsApp channel seam (ADR 0029).

    ``prepare`` is idempotent and deterministic on its inputs (same recipient +
    occurrence => same ``intent_digest``), which the Effect Boundary depends on.
    ``send_prepared`` is idempotent on ``invocation_id``: a crash-retry with the
    same key returns the same receipt and produces no duplicate provider effect.
    """

    @abstractmethod
    async def prepare(
        self,
        occurrence_id: str,
        recipient: PersonReference,
        subject: ResourceReference,
        action_digest: str | None = None,
    ) -> RenderedMessageIntent:
        """Render (``message.prepare``) a digest-stable, address-free message."""

    @abstractmethod
    async def send_prepared(self, request: PreparedSendRequest) -> EffectReceipt:
        """Release the prepared message (``send-prepared``); idempotent on invocation_id."""

    @abstractmethod
    async def reconcile_outcome(self, invocation_id: str) -> ChannelOutcome | None:
        """Best-effort provider lookup for indeterminate resolution (timeout path)."""


class FakeRevalidator(Revalidator):
    """Deterministic in-memory revalidator for tests.

    Validates unless explicitly configured to reject a subject (simulating an
    upstream suppression/cancellation surfacing at revalidation time).
    """

    def __init__(self) -> None:
        self._reject: set[str] = set()
        self.calls: list[str] = []

    def reject(self, *subject_resource_ids: str) -> None:
        self._reject.update(subject_resource_ids)

    async def revalidate(
        self,
        subject: ResourceReference,
        schedule: ScheduleIntent,
        fire_at_utc: datetime.datetime,
    ) -> bool:
        self.calls.append(subject.resource_id)
        return subject.resource_id not in self._reject


class FakeChannelProvider(ChannelProvider):
    """Deterministic in-memory channel provider for tests and fakes (M8).

    Records every prepare/send call so tests can assert dedup and ordering. The
    send path supports chaos hooks (fail N times then succeed, force a timeout)
    and the indeterminate reconciliation lookup, all keyed on ``invocation_id``
    so retries are idempotent.
    """

    def __init__(self) -> None:
        self.prepared: list[str] = []
        self.send_attempts: list[str] = []
        self.send_receipts: dict[str, EffectReceipt] = {}
        self._fail_next_sends: int = 0
        self._always_timeout: bool = False
        self._reconciled_outcome: ChannelOutcome | None = None

    # -- chaos hooks (global; tests exercise one occurrence at a time) ----- #

    def fail_next_sends(self, times: int) -> None:
        """Make the next ``times`` send attempts raise a transient error."""
        self._fail_next_sends = times

    def always_timeout(self, flag: bool = True) -> None:
        """Make every send attempt raise (exhausts retries -> indeterminate)."""
        self._always_timeout = flag

    def set_reconciled_outcome(self, outcome: ChannelOutcome) -> None:
        """Outcome returned by ``reconcile_outcome`` for an unknown invocation."""
        self._reconciled_outcome = outcome

    async def prepare(
        self,
        occurrence_id: str,
        recipient: PersonReference,
        subject: ResourceReference,
        action_digest: str | None = None,
    ) -> RenderedMessageIntent:
        self.prepared.append(occurrence_id)
        # Deterministic content-addressed digest: same inputs => same digest.
        values = {
            "occurrence_id": occurrence_id,
            "recipient": recipient.model_dump(mode="json"),
            "subject": subject.model_dump(mode="json"),
        }
        if action_digest is not None:
            values["action_digest"] = action_digest
        intent_digest = digest(values)
        envelope = digest({"intent": intent_digest, "envelope": "v1"})
        return RenderedMessageIntent(
            intent_digest=intent_digest,
            prepared_message_ref=f"prepared:{occurrence_id}",
            envelope_check_digest=envelope,
        )

    async def send_prepared(self, request: PreparedSendRequest) -> EffectReceipt:
        invocation_id = request.invocation_id
        # Idempotent: a retry with the same invocation_id returns the recorded receipt.
        if invocation_id in self.send_receipts:
            self.send_attempts.append(invocation_id)
            return self.send_receipts[invocation_id]

        if self._always_timeout:
            self.send_attempts.append(invocation_id)
            raise TimeoutError(f"provider send timed out for {invocation_id}")

        if self._fail_next_sends > 0:
            self._fail_next_sends -= 1
            self.send_attempts.append(invocation_id)
            raise RuntimeError(f"simulated send failure for {invocation_id}")

        receipt = EffectReceipt(
            provider_invocation_id=invocation_id,
            outcome="provider_accepted",
            accepted_at=datetime.datetime.now(datetime.UTC),
        )
        self.send_receipts[invocation_id] = receipt
        self.send_attempts.append(invocation_id)
        return receipt

    async def reconcile_outcome(self, invocation_id: str) -> ChannelOutcome | None:
        if invocation_id in self.send_receipts:
            return self.send_receipts[invocation_id].outcome
        return self._reconciled_outcome
