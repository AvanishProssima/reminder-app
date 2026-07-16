from __future__ import annotations

import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from contracts.v1.identifiers import PersonReference, ResourceReference
from contracts.v1.plan import DesiredReminderPlan


class SubjectProjection(BaseModel):
    """An authorized, freshness-bearing projection of one ERP subject.

    ``fields`` holds only JSON-primitive values (strings/numbers) so the subject is
    canonically serializable and its digest is stable. Channel addresses never appear
    here; recipients are opaque Person References resolved upstream by Contact.
    """

    installation_id: str
    resource_type: str
    resource_id: str
    source_version: int
    observed_at: datetime.datetime
    fields: dict[str, Any]
    audience_refs: list[PersonReference] = Field(default_factory=list)


class EvaluationEvidenceBundle(BaseModel):
    """Immutable, content-addressed input to one evaluation (ADR 0087/0088).

    Repeated evaluation of the same policy version and the same bundle must yield
    the same Desired Reminder Plan digest. The bundle is assembled outside the
    evaluator (by an Automation's Context Prefetch); the evaluator never queries
    ERP/Contact itself.
    """

    schema_version: int = 1
    policy_id: str
    policy_version: int
    evaluator_release: str
    assembled_at: datetime.datetime
    subjects: list[SubjectProjection]
    provenance_digest: str


class EvidenceDeficiency(BaseModel):
    """A typed, evidence-bearing reason a subject could not be evaluated."""

    subject: ResourceReference
    code: Literal[
        "missing_anchor",
        "invalid_anchor",
        "empty_audience",
        "stale_evidence",
        "unsupported_subject",
    ]
    detail: str


class EvaluateResult(BaseModel):
    plan: DesiredReminderPlan
    deficiencies: list[EvidenceDeficiency] = Field(default_factory=list)
