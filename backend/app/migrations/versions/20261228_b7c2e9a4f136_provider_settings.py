"""The administrator's choice of provider configuration per role (#48, part 3)

Table `provider_settings` (one row per change, append-only) and, on `profile_runs`, the
configurations a run started with: `retrieval_config_id`, `structuring_config_id`,
`retrieval_config_chosen`. Additive only: a new table and nullable columns with no default and no
backfill, so the previous version runs on the migrated database. A run without a record uses the
configuration default.

Revision ID: b7c2e9a4f136
Revises: a9d3f6c1b284
Create Date: 2026-12-28 09:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b7c2e9a4f136"
down_revision: str | None = "a9d3f6c1b284"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "provider_settings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.Column("provider_config_id", sa.String(length=100), nullable=True),
        sa.Column("previous_config_id", sa.String(length=100), nullable=True),
        sa.Column("updated_by", sa.Uuid(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "role IN ('retrieval', 'structuring')", name=op.f("ck_provider_settings_role")
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"], ["users.id"], name=op.f("fk_provider_settings_updated_by_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_provider_settings")),
    )
    op.create_index("ix_provider_settings_role_seq", "provider_settings", ["role", "seq"])
    op.add_column("profile_runs", sa.Column("retrieval_config_id", sa.String(length=100)))
    op.add_column("profile_runs", sa.Column("structuring_config_id", sa.String(length=100)))
    op.add_column("profile_runs", sa.Column("retrieval_config_chosen", sa.Boolean()))


def downgrade() -> None:
    op.drop_column("profile_runs", "retrieval_config_chosen")
    op.drop_column("profile_runs", "structuring_config_id")
    op.drop_column("profile_runs", "retrieval_config_id")
    op.drop_index("ix_provider_settings_role_seq", table_name="provider_settings")
    op.drop_table("provider_settings")
