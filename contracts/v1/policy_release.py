from __future__ import annotations

import datetime

from pydantic import BaseModel

from contracts.v1.canonical import digest
from contracts.v1.completion import CompletionCriterion
from contracts.v1.escalation import EscalationRule
from contracts.v1.policy import ReminderPolicy


class MessageTemplateRef(BaseModel):
    """Reference to one approved Message Template Release owned by the WhatsApp App.

    The Reminder App never holds template content; ``message.prepare`` validates and
    renders the release (CONTEXT.md "Message Template Release"; ADR 0097).
    """

    template_id: str
    version: int
    locale: str = "en"


class ReminderPolicyRelease(BaseModel):
    """An immutable, versioned Reminder Policy release.

    ``policy`` is the evaluation subset consumed by ``evaluate``. The remaining fields
    are the delivery-time rules the Recipient Occurrence workflow applies: the
    per-recipient Completion Criterion, how long an occurrence waits for that
    evidence before escalation is evaluated, the approved Message Template Release,
    and the optional Escalation Rule (CONTEXT.md "Completion Criterion" and
    "Escalation Rule"; ADR 0094).
    """

    policy: ReminderPolicy
    completion_criterion: CompletionCriterion = "business_acknowledgement"
    acknowledgement_window: datetime.timedelta = datetime.timedelta(days=2)
    template: MessageTemplateRef
    escalation: EscalationRule | None = None


def compute_release_digest(release: ReminderPolicyRelease) -> str:
    return digest(release.model_dump(mode="json"))
