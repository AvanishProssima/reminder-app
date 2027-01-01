from __future__ import annotations

import datetime

import pytest
from pydantic import ValidationError

from contracts.v1.governance import GovernanceCommand, GovernanceCommandType
from contracts.v1.identifiers import ResourceReference


def test_governance_command_round_trips() -> None:
    command = GovernanceCommand(
        command_id="gov-1",
        sequence=1,
        target=ResourceReference(
            installation_id="erp", resource_type="erp.tender/v1", resource_id="t-1"
        ),
        command_type=GovernanceCommandType.withdraw_access,
        issued_at=datetime.datetime(2026, 7, 17, tzinfo=datetime.UTC),
    )
    assert GovernanceCommand.model_validate_json(command.model_dump_json()) == command


def test_governance_sequence_starts_at_one() -> None:
    with pytest.raises(ValidationError):
        GovernanceCommand(
            command_id="gov-0",
            sequence=0,
            target=ResourceReference(
                installation_id="erp", resource_type="erp.tender/v1", resource_id="t-1"
            ),
            command_type=GovernanceCommandType.withdraw_access,
            issued_at=datetime.datetime(2026, 7, 17, tzinfo=datetime.UTC),
        )
