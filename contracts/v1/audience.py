from __future__ import annotations

import datetime

from pydantic import BaseModel, Field

from contracts.v1.identifiers import PersonReference


class AudienceResolution(BaseModel):
    """Provenance-bearing result of resolving an Audience Spec into Person References."""

    person_refs: list[PersonReference]
    resolved_at: datetime.datetime
    selector_digest: str


class AudienceDrift(BaseModel):
    added: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)
    previous_count: int
    current_count: int
    cardinality_within_bounds: bool


def measure_audience_drift(
    previous: AudienceResolution,
    current: AudienceResolution,
    *,
    max_delta_ratio: float = 0.5,
) -> AudienceDrift:
    """Measured difference between two resolutions, evaluated against cardinality bounds.

    Any membership change is not automatically drift; this measures magnitude against
    an Automation's eligible-population risk bound (CONTEXT "Audience Drift").
    """
    prev = {p.resource_id for p in previous.person_refs}
    curr = {p.resource_id for p in current.person_refs}
    added = sorted(curr - prev)
    removed = sorted(prev - curr)
    delta = (len(added) + len(removed)) / max(len(prev), 1)
    return AudienceDrift(
        added=added,
        removed=removed,
        previous_count=len(prev),
        current_count=len(curr),
        cardinality_within_bounds=delta <= max_delta_ratio,
    )
