"""initial reminder schema: outbox, reminder, recipient obligation

Revision ID: 0001_initial
Revises:
Create Date: 2026-07-16
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001_initial"
down_revision: str | None = None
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
        "audit_outbox",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("aggregate_type", sa.String(), nullable=False),
        sa.Column("aggregate_id", sa.String(), nullable=False),
        sa.Column("event_type", sa.String(), nullable=False),
        sa.Column("payload_digest", sa.String(), nullable=False),
        sa.Column("version", sa.BigInteger(), nullable=False),
        *timestamps,
    )

    op.create_table(
        "reminder",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("policy_id", sa.String(), nullable=False),
        sa.Column("policy_version", sa.Integer(), nullable=False),
        sa.Column("reminder_key", sa.String(), nullable=False),
        sa.Column("event_type", sa.String(), nullable=False),
        sa.Column("subject_installation_id", sa.String(), nullable=False),
        sa.Column("subject_resource_type", sa.String(), nullable=False),
        sa.Column("subject_resource_id", sa.String(), nullable=False),
        sa.Column("schedule_payload", sa.JSON(), nullable=False),
        sa.Column("desired_digest", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.UniqueConstraint("policy_id", "reminder_key", name="uq_reminder_policy_key"),
        *timestamps,
    )
    op.create_index("ix_reminder_policy_id", "reminder", ["policy_id"])

    op.create_table(
        "recipient_obligation",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "reminder_id",
            sa.String(),
            sa.ForeignKey("reminder.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("person_installation_id", sa.String(), nullable=False),
        sa.Column("person_resource_id", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.UniqueConstraint(
            "reminder_id", "person_resource_id", name="uq_obligation_reminder_person"
        ),
        *timestamps,
    )
    op.create_index(
        "ix_recipient_obligation_reminder_id", "recipient_obligation", ["reminder_id"]
    )


def downgrade() -> None:
    op.drop_index(
        "ix_recipient_obligation_reminder_id", table_name="recipient_obligation"
    )
    op.drop_table("recipient_obligation")
    op.drop_index("ix_reminder_policy_id", table_name="reminder")
    op.drop_table("reminder")
    op.drop_table("audit_outbox")
