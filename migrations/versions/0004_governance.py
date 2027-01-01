"""owner-local governance fence and purge receipts

Revision ID: 0004_governance
Revises: 0003_orchestration
Create Date: 2026-07-17
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_governance"
down_revision: str | None = "0003_orchestration"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "governance_state",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("installation_id", sa.String(), nullable=False),
        sa.Column("resource_type", sa.String(), nullable=False),
        sa.Column("resource_id", sa.String(), nullable=False),
        sa.Column("last_sequence", sa.BigInteger(), nullable=False),
        sa.Column("access_withdrawn", sa.Boolean(), nullable=False),
        sa.Column("hold_active", sa.Boolean(), nullable=False),
        sa.Column("purge_status", sa.String(), nullable=False),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.UniqueConstraint(
            "installation_id", "resource_type", "resource_id", name="uq_governance_target"
        ),
        *_timestamps(),
    )
    op.create_table(
        "governance_command",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "governance_state_id",
            sa.String(),
            sa.ForeignKey("governance_state.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("command_id", sa.String(), nullable=False),
        sa.Column("sequence", sa.BigInteger(), nullable=False),
        sa.Column("command_type", sa.String(), nullable=False),
        sa.Column("command_digest", sa.String(), nullable=False),
        sa.Column("outcome_payload", sa.JSON(), nullable=False),
        sa.UniqueConstraint("command_id", name="uq_governance_command_id"),
        sa.UniqueConstraint(
            "governance_state_id", "sequence", name="uq_governance_state_sequence"
        ),
        *_timestamps(),
    )
    op.create_index(
        "ix_governance_command_governance_state_id",
        "governance_command",
        ["governance_state_id"],
    )
    op.create_table(
        "owner_purge_receipt",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "governance_state_id",
            sa.String(),
            sa.ForeignKey("governance_state.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("command_id", sa.String(), nullable=False),
        sa.Column("receipt_digest", sa.String(), nullable=False),
        sa.Column("key_id", sa.String(), nullable=False),
        sa.Column("signature", sa.String(), nullable=False),
        sa.Column("purged_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("command_id", name="uq_purge_receipt_command"),
        *_timestamps(),
    )
    op.create_index(
        "ix_owner_purge_receipt_governance_state_id",
        "owner_purge_receipt",
        ["governance_state_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_owner_purge_receipt_governance_state_id", table_name="owner_purge_receipt"
    )
    op.drop_table("owner_purge_receipt")
    op.drop_index(
        "ix_governance_command_governance_state_id", table_name="governance_command"
    )
    op.drop_table("governance_command")
    op.drop_table("governance_state")
