"""recipient occurrence persistence

Revision ID: 0006_recipient_occurrence
Revises: 0005_policy_publication
Create Date: 2026-07-18
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_recipient_occurrence"
down_revision: str | None = "0005_policy_publication"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "recipient_occurrence_m8",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("occurrence_id", sa.String(), nullable=False),
        sa.Column("reminder_id", sa.String(), nullable=False),
        sa.Column("obligation_id", sa.String(), nullable=False),
        sa.Column("schedule_payload", sa.JSON(), nullable=False),
        sa.Column("materialization_payload", sa.JSON(), nullable=False),
        sa.Column("fire_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("policy_digest", sa.String(), nullable=False),
        sa.Column("evidence_digest", sa.String(), nullable=False),
        sa.Column(
            "completion_criterion",
            sa.String(),
            server_default="business_acknowledgement",
            nullable=False,
        ),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.Column("rendered_intent_digest", sa.String(), nullable=True),
        sa.Column("effect_boundary_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivery_invocation_id", sa.String(), nullable=True),
        sa.Column("terminal_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["reminder_id"], ["reminder.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["obligation_id"], ["recipient_obligation.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint("occurrence_id", name="uq_recipient_occurrence_identity"),
    )
    op.create_index(
        "ix_recipient_occurrence_m8_reminder_id", "recipient_occurrence_m8", ["reminder_id"]
    )
    op.create_index(
        "ix_recipient_occurrence_m8_obligation_id", "recipient_occurrence_m8", ["obligation_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_recipient_occurrence_m8_obligation_id", table_name="recipient_occurrence_m8")
    op.drop_index("ix_recipient_occurrence_m8_reminder_id", table_name="recipient_occurrence_m8")
    op.drop_table("recipient_occurrence_m8")
