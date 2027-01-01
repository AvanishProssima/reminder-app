"""policy releases, occurrences, and the consumer inbox

Revision ID: 0003_orchestration
Revises: 0002_acknowledgement
Create Date: 2027-01-01
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_orchestration"
down_revision: str | None = "0002_acknowledgement"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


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
        "reminder_policy_release",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("policy_id", sa.String(), nullable=False),
        sa.Column("policy_version", sa.Integer(), nullable=False),
        sa.Column("release_digest", sa.String(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.UniqueConstraint(
            "policy_id", "policy_version", name="uq_policy_release_version"
        ),
        *timestamps,
    )
    op.create_index(
        "ix_reminder_policy_release_policy_id", "reminder_policy_release", ["policy_id"]
    )

    op.create_table(
        "consumer_inbox",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("consumer_id", sa.String(), nullable=False),
        sa.Column("event_id", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("applied_version", sa.BigInteger(), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.UniqueConstraint("consumer_id", "event_id", name="uq_inbox_consumer_event"),
        *timestamps,
    )
    op.create_index("ix_consumer_inbox_consumer_id", "consumer_inbox", ["consumer_id"])

    op.create_table(
        "recipient_occurrence",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "reminder_id",
            sa.String(),
            sa.ForeignKey("reminder.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "obligation_id",
            sa.String(),
            sa.ForeignKey("recipient_obligation.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("reminder_key", sa.String(), nullable=False),
        sa.Column("policy_id", sa.String(), nullable=False),
        sa.Column("subject_installation_id", sa.String(), nullable=False),
        sa.Column("subject_resource_type", sa.String(), nullable=False),
        sa.Column("subject_resource_id", sa.String(), nullable=False),
        sa.Column("person_installation_id", sa.String(), nullable=False),
        sa.Column("person_resource_id", sa.String(), nullable=False),
        sa.Column("schedule_version", sa.Integer(), nullable=False),
        sa.Column("schedule_payload", sa.JSON(), nullable=False),
        sa.Column("fire_at_utc", sa.DateTime(timezone=True), nullable=True),
        sa.Column("materialization", sa.JSON(), nullable=True),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("policy_version", sa.Integer(), nullable=False),
        sa.Column("rendered_intent_ref", sa.String(), nullable=True),
        sa.Column("rendered_intent_digest", sa.String(), nullable=True),
        sa.Column("delivery_invocation_id", sa.String(), nullable=True),
        sa.Column("channel_message_ref", sa.String(), nullable=True),
        sa.Column("effect_boundary_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("escalated_from", sa.String(), nullable=True),
        sa.Column("escalation_of", sa.String(), nullable=True),
        sa.Column("version", sa.BigInteger(), nullable=False),
        # One scheduled occurrence per (obligation, schedule version). Escalations are
        # exempt: several recipients may escalate to one shared target obligation.
        sa.UniqueConstraint(
            "escalated_from", name="uq_occurrence_escalated_from"
        ),
        *timestamps,
    )
    op.create_index(
        "ix_recipient_occurrence_reminder_id", "recipient_occurrence", ["reminder_id"]
    )
    op.create_index(
        "ix_recipient_occurrence_reminder_key", "recipient_occurrence", ["reminder_key"]
    )
    op.create_index(
        "uq_occurrence_obligation_version",
        "recipient_occurrence",
        ["obligation_id", "schedule_version"],
        unique=True,
        postgresql_where=sa.text("escalated_from IS NULL"),
        sqlite_where=sa.text("escalated_from IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_occurrence_obligation_version", table_name="recipient_occurrence")
    op.drop_index("ix_recipient_occurrence_reminder_key", table_name="recipient_occurrence")
    op.drop_index("ix_recipient_occurrence_reminder_id", table_name="recipient_occurrence")
    op.drop_table("recipient_occurrence")
    op.drop_index("ix_consumer_inbox_consumer_id", table_name="consumer_inbox")
    op.drop_table("consumer_inbox")
    op.drop_index("ix_reminder_policy_release_policy_id", table_name="reminder_policy_release")
    op.drop_table("reminder_policy_release")
