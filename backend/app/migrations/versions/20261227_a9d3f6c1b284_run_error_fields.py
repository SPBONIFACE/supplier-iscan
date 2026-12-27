"""Why and when a run is paused or failed

`profile_runs.error_code`, `error_provider`, `error_config_id`, `errored_at` (#48): codes and
configuration ids only. Nullable, with no default and no backfill, so that the previous version
keeps working while the migration has run and the new revision has not yet replaced it; runs that
failed or paused before read "not recorded".

Revision ID: a9d3f6c1b284
Revises: d4b7e9a1c360
Create Date: 2026-12-27 21:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a9d3f6c1b284"
down_revision: str | None = "d4b7e9a1c360"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("profile_runs", sa.Column("error_code", sa.String(length=40), nullable=True))
    op.add_column("profile_runs", sa.Column("error_provider", sa.String(length=40), nullable=True))
    op.add_column(
        "profile_runs", sa.Column("error_config_id", sa.String(length=200), nullable=True)
    )
    op.add_column("profile_runs", sa.Column("errored_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("profile_runs", "errored_at")
    op.drop_column("profile_runs", "error_config_id")
    op.drop_column("profile_runs", "error_provider")
    op.drop_column("profile_runs", "error_code")
