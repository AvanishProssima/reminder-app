from __future__ import annotations

import datetime
from typing import Literal

from pydantic import BaseModel

from contracts.v1.identifiers import PersonReference


class AcknowledgementIdentityProof(BaseModel):
    """Contact-verified binding of an inbound Channel Identity to a Person or Delegate.

    Reminder consumes this together with the Explicit Acknowledgement Action; it never
    sees raw channel addresses (ADR 0096).
    """

    person: PersonReference
    is_delegate: bool = False
    proof_digest: str


class ExplicitAcknowledgementAction(BaseModel):
    """A provider-native button / signed reply / Reminder capability invocation binding
    the verified Person to the exact Recipient Occurrence, action, expiry, and nonce
    (ADR 0095/0096)."""

    occurrence_id: str
    nonce: str
    action_digest: str
    expires_at: datetime.datetime


class AcknowledgementProposal(BaseModel):
    """Non-authoritative interpretation of free-text communication.

    It may be presented for confirmation/review but CANNOT satisfy a Completion
    Criterion. Free-text acknowledgement is deferred for the first release (ADR 0095).
    """

    occurrence_id: str
    text_digest: str


AcknowledgeStatus = Literal[
    "acknowledged",
    "rejected_unknown_nonce",
    "rejected_already_used",
    "rejected_expired",
    "rejected_wrong_sender",
    "rejected_action_mismatch",
]


class AcknowledgeResult(BaseModel):
    occurrence_id: str
    status: AcknowledgeStatus
    satisfied: bool
