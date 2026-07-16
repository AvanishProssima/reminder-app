"""acknowledgement nonce ledger and business acknowledgement

Revision ID: 0002_acknowledgement
Revises: 0001_initial
Create Date: 2026-07-16
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_acknowledgement"
down_revision: str | None = "0001_initial"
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
        "acknowledgement_nonce",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("occurrence_id", sa.String(), nullable=False),
        sa.Column("obligation_id", sa.String(), nullable=False),
        sa.Column("nonce", sa.String(), nullable=False),
        sa.Column("permitted_person_resource_id", sa.String(), nullable=False),
        sa.Column("delegate_authorized", sa.Boolean(), nullable=False),
        sa.Column("action_digest", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.UniqueConstraint("nonce", name="uq_ack_nonce"),
        *timestamps,
    )
    op.create_index(
        "ix_acknowledgement_nonce_occurrence_id", "acknowledgement_nonce", ["occurrence_id"]
    )

    op.create_table(
        "business_acknowledgement",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("occurrence_id", sa.String(), nullable=False),
        sa.Column("obligation_id", sa.String(), nullable=False),
        sa.Column("person_resource_id", sa.String(), nullable=False),
        sa.Column("action_digest", sa.String(), nullable=False),
        sa.Column("nonce", sa.String(), nullable=False),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.UniqueConstraint("occurrence_id", name="uq_business_ack_occurrence"),
        sa.UniqueConstraint("nonce", name="uq_business_ack_nonce"),
        *timestamps,
    )
    op.create_index(
        "ix_business_acknowledgement_occurrence_id", "business_acknowledgement", ["occurrence_id"]
    )


def downgrade() -> None:
    op.drop_index(
        "ix_business_acknowledgement_occurrence_id", table_name="business_acknowledgement"
    )
    op.drop_table("business_acknowledgement")
    op.drop_index("ix_acknowledgement_nonce_occurrence_id", table_name="acknowledgement_nonce")
    op.drop_table("acknowledgement_nonce")
