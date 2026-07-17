"""orchestration work outbox (Consumer side of one-workflow-per-occurrence, ADR 0027)

Revision ID: 0003_orchestration
Revises: 0002_acknowledgement
Create Date: 2026-07-17
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_orchestration"
down_revision: str | None = "0002_acknowledgement"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    timestamps = [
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

    op.create_table(
        "work_outbox",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("occurrence_id", sa.String(), nullable=False),
        sa.Column("command_type", sa.String(), nullable=False),
        sa.Column("payload_digest", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.UniqueConstraint(
            "occurrence_id", "command_type", name="uq_work_outbox_occurrence_command"
        ),
        *timestamps,
    )
    op.create_index("ix_work_outbox_occurrence_id", "work_outbox", ["occurrence_id"])


def downgrade() -> None:
    op.drop_index("ix_work_outbox_occurrence_id", table_name="work_outbox")
    op.drop_table("work_outbox")
