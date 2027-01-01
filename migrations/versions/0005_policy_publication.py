"""immutable policy release and Automation binding publications

Revision ID: 0005_policy_publication
Revises: 0004_governance
Create Date: 2026-07-18
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_policy_publication"
down_revision: str | None = "0004_governance"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "policy_release_publication",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("policy_id", sa.String(), nullable=False),
        sa.Column("release_version", sa.Integer(), nullable=False),
        sa.Column("release_digest", sa.String(), nullable=False),
        sa.Column("canonical_payload", sa.LargeBinary(), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.UniqueConstraint("policy_id", "release_version", name="uq_policy_release_identity"),
        sa.UniqueConstraint("release_digest", name="uq_policy_release_digest"),
        sa.UniqueConstraint(
            "policy_id",
            "release_version",
            "release_digest",
            name="uq_policy_release_exact_reference",
        ),
        *_timestamps(),
    )
    op.create_table(
        "automation_binding_publication",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("binding_id", sa.String(), nullable=False),
        sa.Column("binding_version", sa.Integer(), nullable=False),
        sa.Column("binding_digest", sa.String(), nullable=False),
        sa.Column("canonical_payload", sa.LargeBinary(), nullable=False),
        sa.Column("policy_id", sa.String(), nullable=False),
        sa.Column("release_version", sa.Integer(), nullable=False),
        sa.Column("release_digest", sa.String(), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.UniqueConstraint(
            "binding_id", "binding_version", name="uq_automation_binding_identity"
        ),
        sa.UniqueConstraint("binding_digest", name="uq_automation_binding_digest"),
        sa.ForeignKeyConstraint(
            ["policy_id", "release_version", "release_digest"],
            [
                "policy_release_publication.policy_id",
                "policy_release_publication.release_version",
                "policy_release_publication.release_digest",
            ],
            name="fk_automation_binding_release",
        ),
        *_timestamps(),
    )


def downgrade() -> None:
    op.drop_table("automation_binding_publication")
    op.drop_table("policy_release_publication")
