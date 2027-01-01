"""Governance-control contracts for Reminder-owned copies (ADR 0111)."""

from __future__ import annotations

import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from contracts.v1.identifiers import ResourceReference


class GovernanceCommandType(StrEnum):
    withdraw_access = "withdraw_access"
    apply_hold = "apply_hold"
    release_hold = "release_hold"
    inventory_owned_copies = "inventory_owned_copies"
    purge_owned_copies = "purge_owned_copies"


class GovernanceCommand(BaseModel):
    """One strictly ordered governance command for an upstream resource."""

    model_config = ConfigDict(frozen=True)

    command_id: str
    sequence: int = Field(ge=1)
    target: ResourceReference
    command_type: GovernanceCommandType
    issued_at: datetime.datetime


class OwnedCopyInventory(BaseModel):
    model_config = ConfigDict(frozen=True)

    reminder_count: int = Field(ge=0)
    obligation_count: int = Field(ge=0)
    inventory_digest: str


class GovernanceCommandOutcome(BaseModel):
    model_config = ConfigDict(frozen=True)

    command_id: str
    sequence: int
    status: str  # accepted | completed | rejected | indeterminate
    reason: str | None = None
    inventory: OwnedCopyInventory | None = None


class OwnerPurgeReceipt(BaseModel):
    """Owner assertion that all locally inventoried copies were purged."""

    model_config = ConfigDict(frozen=True)

    schema_version: str = "gov://reminder/receipt/v1"
    owner_app_id: str = "reminder"
    command_id: str
    sequence: int
    target: ResourceReference
    inventory_digest: str
    purged_at: datetime.datetime


class SignedOwnerPurgeReceipt(BaseModel):
    model_config = ConfigDict(frozen=True)

    receipt: OwnerPurgeReceipt
    key_id: str
    signature: str
