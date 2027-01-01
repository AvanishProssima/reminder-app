"""durable delivery and acknowledgement signals

Revision ID: 0008_delivery_acknowledgement
Revises: 0007_automation_intake
Create Date: 2026-07-18
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_delivery_acknowledgement"
down_revision: str | None = "0007_automation_intake"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "acknowledgement_nonce",
        sa.Column(
            "permitted_person_installation_id",
            sa.String(),
            server_default="contact",
            nullable=False,
        ),
    )
    with op.batch_alter_table("work_outbox") as batch:
        batch.add_column(sa.Column("command_id", sa.String(), nullable=True))
    op.execute(
        "UPDATE work_outbox SET command_id = command_type || ':' || occurrence_id "
        "WHERE command_id IS NULL"
    )
    with op.batch_alter_table("work_outbox") as batch:
        batch.alter_column("command_id", nullable=False)
        batch.drop_constraint("uq_work_outbox_occurrence_command", type_="unique")
        batch.create_unique_constraint("uq_work_outbox_command_id", ["command_id"])


def downgrade() -> None:
    with op.batch_alter_table("work_outbox") as batch:
        batch.drop_constraint("uq_work_outbox_command_id", type_="unique")
        batch.create_unique_constraint(
            "uq_work_outbox_occurrence_command", ["occurrence_id", "command_type"]
        )
        batch.drop_column("command_id")
    op.drop_column("acknowledgement_nonce", "permitted_person_installation_id")
