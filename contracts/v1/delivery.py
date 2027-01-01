"""Delivery contracts the Recipient Occurrence workflow speaks to its neighbours.

These are the shapes the Reminder App exchanges with the WhatsApp App (prepare, send,
reconcile) and the ERP App (live revalidation). They are consumed through the App
Gateway; in this repository they are satisfied by the fakes in ``test_support`` until
the real Apps implement them (APP_PLATFORM_CONTRACTS.md §Message preparation
ownership; ADR 0031, 0049, 0099).
"""

from __future__ import annotations

import datetime
from typing import Literal

from pydantic import BaseModel, Field

from contracts.v1.identifiers import PersonReference, ResourceReference

#: Typed outcome statuses a Gateway caller may receive (APP_PLATFORM_CONTRACTS.md).
OutcomeStatus = Literal[
    "succeeded",
    "denied",
    "invalid",
    "not_found",
    "conflict",
    "rate_limited",
    "temporarily_unavailable",
    "timeout",
    "cancelled",
    "failed",
    "indeterminate",
]


#: Normalized provider evidence, ordered: acceptance, then delivery, then read.
ProviderOutcome = Literal["provider_accepted", "delivered", "read", "failed"]


class PrepareRequest(BaseModel):
    """Input to ``whatsapp.message.prepare/v1``: an approved template plus typed values."""

    template_id: str
    template_version: int
    locale: str = "en"
    variables: dict[str, str]


class RenderedMessageIntent(BaseModel):
    """The WhatsApp-owned immutable result of ``message.prepare`` (ADR 0097/0098).

    Reminder stores the reference and digest only; exact content stays with WhatsApp.
    """

    intent_ref: str
    intent_digest: str
    template_id: str
    template_version: int


class SendPreparedRequest(BaseModel):
    """Input to ``whatsapp.message.send-prepared/v1`` with a stable invocation id."""

    intent_ref: str
    intent_digest: str
    person: PersonReference
    business_reference: str = Field(description="Recipient Occurrence id, for correlation")
    invocation_id: str


class EffectReceipt(BaseModel):
    """WhatsApp's authoritative record of whether a send effect is absent or committed."""

    invocation_id: str
    effect: Literal["absent", "committed", "indeterminate"]
    channel_message_ref: str | None = None


class TypedOutcome(BaseModel):
    """The Gateway's typed result. Consumers branch on ``status``, never on strings."""

    invocation_id: str
    status: OutcomeStatus
    result: dict[str, object] = Field(default_factory=dict)
    effect_receipt: EffectReceipt | None = None
    completed_at: datetime.datetime | None = None


class RevalidatedSubject(BaseModel):
    """One subject's policy-critical fields, re-read live immediately before an effect."""

    subject: ResourceReference
    source_version: int
    fields: dict[str, object]
    audience: list[PersonReference] = Field(default_factory=list)


class ChannelMessageEvent(BaseModel):
    """A typed, versioned provider outcome published by the WhatsApp App (ADR 0100).

    ``outcome`` is normalized; raw provider payloads never reach this App.
    """

    event_id: str
    channel_message_ref: str
    invocation_id: str
    business_reference: str
    outcome: ProviderOutcome
    occurred_at: datetime.datetime
