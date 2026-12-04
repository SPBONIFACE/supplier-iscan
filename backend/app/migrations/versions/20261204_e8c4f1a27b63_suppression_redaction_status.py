"""The state of the job that applies a suppression entry to existing profiles (#46)

Revision ID: e8c4f1a27b63
Revises: d7b3e8f52a19
Create Date: 2026-12-04 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e8c4f1a27b63"
down_revision: str | None = "d7b3e8f52a19"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("suppression_entries", sa.Column("redaction_status", sa.String(length=20)))
    op.add_column("suppression_entries", sa.Column("redaction_profiles_affected", sa.Integer()))
    op.create_check_constraint(
        op.f("ck_suppression_entries_redaction_status"),
        "suppression_entries",
        "redaction_status IS NULL OR redaction_status IN ('pending', 'completed', 'failed')",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_suppression_entries_redaction_status"), "suppression_entries", type_="check"
    )
    op.drop_column("suppression_entries", "redaction_profiles_affected")
    op.drop_column("suppression_entries", "redaction_status")
