"""Versioned Reminder HTTP capability request contracts."""

from __future__ import annotations

import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

from contracts.v1.acknowledgement import (
    AcknowledgementIdentityProof,
    ExplicitAcknowledgementAction,
)
from contracts.v1.channel import ChannelMessageEvent
from contracts.v1.dependencies import EventDelivery
from contracts.v1.evidence import EvaluationEvidenceBundle
from contracts.v1.identifiers import ResourceReference
from contracts.v1.plan import DesiredReminderPlan


class EvaluateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    policy_id: str
    release_version: int
    evidence: EvaluationEvidenceBundle


class ReconcileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan: DesiredReminderPlan


class AutomationInvocationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invocation_id: str
    policy_id: str
    release_version: int
    binding_id: str
    trigger: Literal["scheduled", "event"]
    subject: ResourceReference
    logical_time: datetime.datetime
    minimum_source_version: int | None = None


class AcknowledgementRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: ExplicitAcknowledgementAction
    identity_proof: AcknowledgementIdentityProof
    logical_time: datetime.datetime


class ChannelEventRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    delivery: EventDelivery
    event: ChannelMessageEvent
    logical_time: datetime.datetime


class ApiError(BaseModel):
    code: str
    message: str
