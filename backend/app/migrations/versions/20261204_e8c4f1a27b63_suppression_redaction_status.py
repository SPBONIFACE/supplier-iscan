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
    # Entries added through the API of #239, before the job existed, have not been applied to
    # existing profiles: each active one gets its job now (the worker drains it on its next
    # start), and is `pending` until it completes. An entry already removed is not applied (its
    # removal asked for no redaction); it is recorded `completed` with 0 profiles, so that no
    # status stays `pending` with no job behind it.
    op.execute(
        """
        INSERT INTO jobs (id, kind, payload, state, attempts, created_at)
        SELECT gen_random_uuid(), 'suppression_entry',
               json_build_object('entry_id', id::text), 'queued', 0, now()
        FROM suppression_entries
        WHERE redaction_status IS NULL AND removed_at IS NULL
        """
    )
    op.execute(
        "UPDATE suppression_entries SET redaction_status = 'pending' "
        "WHERE redaction_status IS NULL AND removed_at IS NULL"
    )
    op.execute(
        "UPDATE suppression_entries "
        "SET redaction_status = 'completed', redaction_profiles_affected = 0 "
        "WHERE redaction_status IS NULL"
    )


def downgrade() -> None:
    op.execute("DELETE FROM jobs WHERE kind = 'suppression_entry' AND state = 'queued'")
    op.drop_constraint(
        op.f("ck_suppression_entries_redaction_status"), "suppression_entries", type_="check"
    )
    op.drop_column("suppression_entries", "redaction_profiles_affected")
    op.drop_column("suppression_entries", "redaction_status")
