"""The profile language of a run

`profile_runs.profile_language`: the language of the supplier card and its PDF. Existing runs take
the language chosen in the latest identity chat of their identity, else English (what the
assessment used until now).

Revision ID: d4b7e9a1c360
Revises: c7d1f4a82e56
Create Date: 2026-12-25 21:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d4b7e9a1c360"
down_revision: str | None = "c7d1f4a82e56"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "profile_runs",
        sa.Column("profile_language", sa.String(length=2), server_default="en", nullable=False),
    )
    op.execute(
        """
        UPDATE profile_runs SET profile_language = latest.profile_language
        FROM (
            SELECT DISTINCT ON (identity_id) identity_id, profile_language
            FROM identity_sessions
            WHERE identity_id IS NOT NULL
            ORDER BY identity_id, created_at DESC
        ) AS latest
        WHERE latest.identity_id = profile_runs.identity_id
        """
    )
    op.create_check_constraint(
        op.f("ck_profile_runs_profile_language"),
        "profile_runs",
        "profile_language IN ('en', 'fr')",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_profile_runs_profile_language"), "profile_runs", type_="check")
    op.drop_column("profile_runs", "profile_language")
