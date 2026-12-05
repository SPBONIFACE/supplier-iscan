"""Document contents in the database (#41)

Owner decision, 5 Dec 2026: the bytes of each document version are kept in PostgreSQL, in their own
table, instead of a folder (DOCUMENT_STORAGE_DIR, removed). The version row loses its storage key.
A stored content is immutable: a trigger refuses any UPDATE or DELETE of a row (TRUNCATE, used only
by the tests, is not a row change).

Revision ID: a4c8e2f61b93
Revises: f2a6c9d41e87
Create Date: 2026-12-05 15:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a4c8e2f61b93"
down_revision: str | None = "f2a6c9d41e87"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FUNCTION = "document_contents_immutable"
_TRIGGER = "document_contents_immutable"


def upgrade() -> None:
    op.create_table(
        "document_contents",
        sa.Column("document_version_id", sa.Uuid(), nullable=False),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.CheckConstraint(
            "octet_length(content) > 0", name=op.f("ck_document_contents_content_not_empty")
        ),
        sa.ForeignKeyConstraint(
            ["document_version_id"],
            ["document_versions.id"],
            name=op.f("fk_document_contents_document_version_id_document_versions"),
        ),
        sa.PrimaryKeyConstraint("document_version_id", name=op.f("pk_document_contents")),
    )
    op.execute(
        f"""
        CREATE FUNCTION {_FUNCTION}() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'a stored document content is never changed or deleted';
        END;
        $$
        """
    )
    op.execute(
        f"CREATE TRIGGER {_TRIGGER} BEFORE UPDATE OR DELETE ON document_contents "
        f"FOR EACH ROW EXECUTE FUNCTION {_FUNCTION}()"
    )
    op.drop_constraint(
        op.f("uq_document_versions_storage_key"), "document_versions", type_="unique"
    )
    op.drop_column("document_versions", "storage_key")


def downgrade() -> None:
    # The key of the folder layout: 32 hexadecimal characters, from the version id. The contents
    # are not written back to a folder.
    op.add_column(
        "document_versions",
        sa.Column("storage_key", sa.String(length=64), nullable=True),
    )
    op.execute("UPDATE document_versions SET storage_key = replace(id::text, '-', '')")
    op.alter_column("document_versions", "storage_key", nullable=False)
    op.create_unique_constraint(
        op.f("uq_document_versions_storage_key"), "document_versions", ["storage_key"]
    )
    op.execute(f"DROP TRIGGER {_TRIGGER} ON document_contents")
    op.execute(f"DROP FUNCTION {_FUNCTION}()")
    op.drop_table("document_contents")
