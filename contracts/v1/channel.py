"""Channel provider seam (WhatsApp-facing) consumed contracts (ADR 0029/0080).

Reminder never sees raw phone/email or provider internals. It holds only opaque
``PersonReference`` + digests and calls this seam through short-lived, idempotent
operations. The concrete backing is the WhatsApp App in production and a
deterministic fake in tests; both implement the same frozen contract surface.
"""

from __future__ import annotations

import datetime
from typing import Literal

from pydantic import BaseModel

from contracts.v1.identifiers import PersonReference

#: Provider evidence outcomes normalized onto the occurrence lifecycle.
ChannelOutcome = Literal["provider_accepted", "delivered", "read", "failed"]


class RenderedMessageIntent(BaseModel):
    """Output of ``message.prepare`` (ADR 0029).

    A prepared, digest-stable message ready to send. Reminder stores only the
    digest and the opaque provider message reference — never message content.
    ``intent_digest`` is content-addressed so a deterministic ``prepare`` of the
    same inputs yields the same digest byte-for-byte (the Effect Boundary relies
    on this stability across crash-retries).
    """

    intent_digest: str
    prepared_message_ref: str
    envelope_check_digest: str = ""


class EffectReceipt(BaseModel):
    """Output of ``send-prepared``: proof the provider accepted the send.

    Carries a provider-side ``invocation_id`` used as the idempotency key for the
    send: a crash-retry with the same key must return the same receipt (no
    duplicate provider effect).
    """

    provider_invocation_id: str
    outcome: ChannelOutcome
    accepted_at: datetime.datetime


ChannelMessageEventKind = Literal["provider_accepted", "delivered", "read", "failed"]


class ChannelMessageEvent(BaseModel):
    """An inbound Channel Message Event bound to one Recipient Occurrence.

    Reminder consumes these as Lifecycle evidence; they never carry raw addresses.
    """

    occurrence_id: str
    kind: ChannelMessageEventKind
    observed_at: datetime.datetime
    provider_message_ref: str = ""


class PreparedSendRequest(BaseModel):
    """The opaque payload passed to ``send-prepared`` (no addresses, only refs)."""

    occurrence_id: str
    recipient: PersonReference
    intent_digest: str
    prepared_message_ref: str
    invocation_id: str
