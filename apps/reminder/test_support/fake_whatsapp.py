"""In-process stand-in for the WhatsApp App.

Owns what the real App owns (ADR 0099): Rendered Message Intents, Channel Messages, and
Effect Receipts. The Reminder App only ever receives references and digests. The
behaviours the workflow depends on are reproduced faithfully:

- ``prepare`` is effect-free and deterministic: the same template and variables always
  render to the same intent digest.
- ``send_prepared`` honours the stable invocation id. An exact replay returns the
  original Effect Receipt and releases nothing new; the same invocation id with a
  different request is a conflict.
- A test can script faults. ``ResponseLost`` is the dangerous case: the provider effect
  was released and recorded, but the caller never hears back (ADR 0049).
"""

from __future__ import annotations

import datetime
from collections.abc import Awaitable, Callable

from contracts.v1.canonical import digest
from contracts.v1.delivery import (
    ChannelMessageEvent,
    EffectReceipt,
    PrepareRequest,
    ProviderOutcome,
    RenderedMessageIntent,
    SendPreparedRequest,
    TypedOutcome,
)


class SendFault(Exception):
    """Base class for scripted send faults raised from a send hook."""


class ProviderRejected(SendFault):
    """The provider refused the message; no effect occurred."""


class ResponseLost(SendFault):
    """The effect may have been released but the response never arrived."""


class IntentUnknown(Exception):
    """``send_prepared`` was given an intent this App never rendered."""


class InvocationConflict(Exception):
    """The same invocation id was reused with a different canonical request."""


class FakeWhatsApp:
    def __init__(self) -> None:
        self._intents: dict[str, RenderedMessageIntent] = {}
        self._requests: dict[str, str] = {}
        self._receipts: dict[str, EffectReceipt] = {}
        self._business_refs: dict[str, str] = {}
        self.sends: list[SendPreparedRequest] = []
        self.outbox: list[ChannelMessageEvent] = []
        self._on_send: Callable[[SendPreparedRequest], Awaitable[None]] | None = None
        self.unresolvable = False  # script: reconcile can never prove the outcome
        self._seq = 0

    # -- scripting hooks -------------------------------------------------

    def on_send(self, hook: Callable[[SendPreparedRequest], Awaitable[None]]) -> None:
        """Run ``hook`` just before a send is released; raise a SendFault to inject one."""
        self._on_send = hook

    def emit(
        self, invocation_id: str, outcome: ProviderOutcome, at: datetime.datetime | None = None
    ) -> None:
        """Publish a normalized Channel Message Event, as the real App does (ADR 0100)."""
        self._seq += 1
        self.outbox.append(
            ChannelMessageEvent(
                event_id=f"evt_{self._seq:04d}",
                channel_message_ref=self.channel_message_for(invocation_id),
                invocation_id=invocation_id,
                business_reference=self._business_refs[invocation_id],
                outcome=outcome,
                occurred_at=at or datetime.datetime.now(datetime.UTC),
            )
        )

    def channel_message_for(self, invocation_id: str) -> str:
        receipt = self._receipts.get(invocation_id)
        assert receipt is not None and receipt.channel_message_ref is not None
        return receipt.channel_message_ref

    # -- capabilities ----------------------------------------------------

    async def prepare(self, request: PrepareRequest) -> RenderedMessageIntent:
        template = f"{request.template_id}@v{request.template_version}:{request.locale}"
        intent_digest = digest({"template": template, "variables": request.variables})
        existing = self._intents.get(intent_digest)
        if existing is not None:
            return existing
        intent = RenderedMessageIntent(
            intent_ref=f"whatsapp-rendered://{intent_digest.removeprefix('sha256:')[:32]}",
            intent_digest=intent_digest,
            template_id=request.template_id,
            template_version=request.template_version,
        )
        self._intents[intent_digest] = intent
        return intent

    async def send_prepared(self, request: SendPreparedRequest) -> TypedOutcome:
        request_digest = digest(request.model_dump(mode="json"))
        previous = self._requests.get(request.invocation_id)
        if previous is not None and previous != request_digest:
            raise InvocationConflict(request.invocation_id)
        if previous is not None:
            # exact replay: the original receipt, and nothing new is released
            return self._outcome(request.invocation_id)

        intent = self._intents.get(request.intent_digest)
        if intent is None or intent.intent_ref != request.intent_ref:
            raise IntentUnknown(request.intent_ref)

        if self._on_send is not None:
            await self._on_send(request)

        if request.invocation_id in self._receipts:
            # a hook already released this effect and lost the response
            self._requests[request.invocation_id] = request_digest
            return self._outcome(request.invocation_id)

        return self._commit(request, request_digest)

    async def reconcile_invocation(self, invocation_id: str) -> EffectReceipt:
        """Effect-free reconciliation read (APP_PLATFORM_CONTRACTS.md §Effect Receipt)."""
        if self.unresolvable:
            return EffectReceipt(invocation_id=invocation_id, effect="indeterminate")
        return self._receipts.get(invocation_id) or EffectReceipt(
            invocation_id=invocation_id, effect="absent"
        )

    async def release_without_response(self, request: SendPreparedRequest) -> None:
        """Hook helper: commit the effect, then vanish so the caller never gets a reply."""
        self._commit(request, digest(request.model_dump(mode="json")))
        raise ResponseLost(request.invocation_id)

    def _commit(self, request: SendPreparedRequest, request_digest: str) -> TypedOutcome:
        receipt = EffectReceipt(
            invocation_id=request.invocation_id,
            effect="committed",
            channel_message_ref=f"wamsg_{request.invocation_id}",
        )
        self._requests[request.invocation_id] = request_digest
        self._receipts[request.invocation_id] = receipt
        self._business_refs[request.invocation_id] = request.business_reference
        self.sends.append(request)
        return TypedOutcome(
            invocation_id=request.invocation_id,
            status="succeeded",
            result={"channel_message_ref": receipt.channel_message_ref},
            effect_receipt=receipt,
        )

    def _outcome(self, invocation_id: str) -> TypedOutcome:
        receipt = self._receipts[invocation_id]
        return TypedOutcome(
            invocation_id=invocation_id,
            status="succeeded",
            result={"channel_message_ref": receipt.channel_message_ref},
            effect_receipt=receipt,
        )
