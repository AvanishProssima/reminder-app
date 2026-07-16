from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from contracts.v1.identifiers import PersonReference

#: How a successful escalation affects the original Recipient Obligation and group
#: completion (ADR 0094).
EscalationEffect = Literal["supplements", "satisfies", "transfers", "leaves_outstanding"]


class EscalationRule(BaseModel):
    """A versioned policy rule declaring what unmet outcome triggers which new target,
    timing, content, and effect. Target resolution is governed/dynamic, never a
    hardcoded manager lookup (ADR 0094)."""

    rule_id: str
    version: int
    target: PersonReference
    effect_on_original: EscalationEffect = "leaves_outstanding"
