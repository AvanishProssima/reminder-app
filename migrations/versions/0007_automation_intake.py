"""automation event intake and lifecycle publication

Revision ID: 0007_automation_intake
Revises: 0006_recipient_occurrence
Create Date: 2026-07-18
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_automation_intake"
down_revision: str | None = "0006_recipient_occurrence"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "audit_outbox",
        sa.Column("publication_status", sa.String(), server_default="pending", nullable=False),
    )
    op.add_column(
        "audit_outbox",
        sa.Column("publication_attempts", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "audit_outbox", sa.Column("published_at", sa.DateTime(timezone=True), nullable=True)
    )

    op.create_table(
        "event_inbox",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("event_id", sa.String(), nullable=False),
        sa.Column("envelope_digest", sa.String(), nullable=False),
        sa.Column("event_type", sa.String(), nullable=False),
        sa.Column("aggregate_installation_id", sa.String(), nullable=False),
        sa.Column("aggregate_resource_type", sa.String(), nullable=False),
        sa.Column("aggregate_resource_id", sa.String(), nullable=False),
        sa.Column("aggregate_version", sa.BigInteger(), nullable=False),
        sa.Column("payload_evidence_digest", sa.String(), nullable=False),
        sa.Column("delivery_id", sa.String(), nullable=False),
        sa.Column("delivery_attempt", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), server_default="received", nullable=False),
        sa.Column("gap_from_version", sa.BigInteger(), nullable=True),
        sa.Column("gap_to_version", sa.BigInteger(), nullable=True),
        sa.Column("failure_reason", sa.String(), nullable=True),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("event_id", name="uq_event_inbox_event_id"),
    )
    op.create_index("ix_event_inbox_status", "event_inbox", ["status"])

    op.create_table(
        "aggregate_event_cursor",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("aggregate_installation_id", sa.String(), nullable=False),
        sa.Column("aggregate_resource_type", sa.String(), nullable=False),
        sa.Column("aggregate_resource_id", sa.String(), nullable=False),
        sa.Column("last_applied_version", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint(
            "aggregate_installation_id",
            "aggregate_resource_type",
            "aggregate_resource_id",
            name="uq_aggregate_event_cursor",
        ),
    )


def downgrade() -> None:
    op.drop_table("aggregate_event_cursor")
    op.drop_index("ix_event_inbox_status", table_name="event_inbox")
    op.drop_table("event_inbox")
    op.drop_column("audit_outbox", "published_at")
    op.drop_column("audit_outbox", "publication_attempts")
    op.drop_column("audit_outbox", "publication_status")
