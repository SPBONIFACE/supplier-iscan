"""Deletion of a profile and of the organisation's data (#43)

- `profile_runs.deleted_at`, and `profile_runs.identity_id` nullable: a deleted profile stays as a
  record with no supplier content and no identity link (spec Data model, owner decision 15 Dec
  2026), so it still counts against the quota and its LLM usage rows keep the run id.
- `data_deletion_requests` (spec Data model: DataDeletionRequest).
- `usage_events.kind` widened with `profile_deleted` and `organisation_data_deleted`.
- A trigger on every table of a run's content refuses a new row for a deleted run. It locks the
  run row (`FOR SHARE`) before reading `deleted_at`, so a write and a deletion are serialised:
  a write that comes first is removed by the deletion, which waits for it; a write that comes
  after is refused. So the worker, a review or a suppression job never leaves a row behind.

Revision ID: b6e2d9f4a713
Revises: a4c8e2f61b93
Create Date: 2026-12-15 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b6e2d9f4a713"
down_revision: str | None = "a4c8e2f61b93"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FUNCTION = "refuse_rows_of_deleted_run"
# The tables of a run's content at this revision (`app.deletion.data_classes.RUN_CONTENT`).
_RUN_TABLES = (
    "sources",
    "facts",
    "assessment_statements",
    "buyer_inputs",
    "run_failures",
    "crawl_permissions",
)
_KINDS = "'login', 'login_failed', 'run'"
_NEW_KINDS = "'profile_deleted', 'organisation_data_deleted'"


def _trigger(table: str) -> str:
    return f"{table}_refuse_deleted_run"


def upgrade() -> None:
    op.add_column(
        "profile_runs", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.alter_column("profile_runs", "identity_id", existing_type=sa.Uuid(), nullable=True)

    op.create_table(
        "data_deletion_requests",
        sa.Column("requested_by", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("counts", sa.JSON(), nullable=True),
        sa.Column(
            "requested_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organisation_id", sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending', 'completed', 'failed')",
            name=op.f("ck_data_deletion_requests_status"),
        ),
        sa.ForeignKeyConstraint(
            ["organisation_id"],
            ["organisations.id"],
            name=op.f("fk_data_deletion_requests_organisation_id_organisations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"],
            ["users.id"],
            name=op.f("fk_data_deletion_requests_requested_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_data_deletion_requests")),
    )
    op.create_index(
        op.f("ix_data_deletion_requests_organisation_id"),
        "data_deletion_requests",
        ["organisation_id"],
        unique=False,
    )
    op.create_index(
        "ix_data_deletion_requests_organisation_id_requested_at",
        "data_deletion_requests",
        ["organisation_id", "requested_at"],
        unique=False,
    )

    op.drop_constraint(op.f("ck_usage_events_kind"), "usage_events", type_="check")
    op.create_check_constraint(
        op.f("ck_usage_events_kind"), "usage_events", f"kind IN ({_KINDS}, {_NEW_KINDS})"
    )

    op.execute(
        """
        CREATE FUNCTION refuse_rows_of_deleted_run() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            run_deleted_at timestamptz;
        BEGIN
            SELECT deleted_at INTO run_deleted_at FROM profile_runs
            WHERE id = NEW.run_id FOR SHARE;
            IF run_deleted_at IS NOT NULL THEN
                RAISE EXCEPTION 'the profile run is deleted';
            END IF;
            RETURN NEW;
        END;
        $$
        """
    )
    for table in _RUN_TABLES:
        op.execute(
            f"CREATE TRIGGER {_trigger(table)} BEFORE INSERT ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION {_FUNCTION}()"
        )


def downgrade() -> None:
    for table in _RUN_TABLES:
        op.execute(f"DROP TRIGGER {_trigger(table)} ON {table}")
    op.execute(f"DROP FUNCTION {_FUNCTION}()")

    op.execute(
        "DELETE FROM usage_events WHERE kind IN ('profile_deleted', 'organisation_data_deleted')"
    )
    op.drop_constraint(op.f("ck_usage_events_kind"), "usage_events", type_="check")
    op.create_check_constraint(op.f("ck_usage_events_kind"), "usage_events", f"kind IN ({_KINDS})")

    op.drop_index(
        "ix_data_deletion_requests_organisation_id_requested_at",
        table_name="data_deletion_requests",
    )
    op.drop_index(
        op.f("ix_data_deletion_requests_organisation_id"), table_name="data_deletion_requests"
    )
    op.drop_table("data_deletion_requests")

    # A deleted record has no identity: it cannot exist without `deleted_at`. Its LLM usage rows
    # lose the run id (foreign key SET NULL), as before this revision.
    op.execute("DELETE FROM profile_runs WHERE identity_id IS NULL")
    op.alter_column("profile_runs", "identity_id", existing_type=sa.Uuid(), nullable=False)
    op.drop_column("profile_runs", "deleted_at")
