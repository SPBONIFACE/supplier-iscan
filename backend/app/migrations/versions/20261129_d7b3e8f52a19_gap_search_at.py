"""When the targeted search for empty fields of a run was made (#191)

Revision ID: d7b3e8f52a19
Revises: c5a8d2e61f37
Create Date: 2026-11-29 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d7b3e8f52a19"
down_revision: str | None = "c5a8d2e61f37"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("profile_runs", sa.Column("gap_search_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("profile_runs", "gap_search_at")
