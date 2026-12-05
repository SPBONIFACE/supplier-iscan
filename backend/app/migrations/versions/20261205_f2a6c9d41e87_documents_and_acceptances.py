"""Published document versions and acceptances (#41)

The files of the document versions are stored outside the database (DOCUMENT_STORAGE_DIR); a row
holds their SHA-256 and where they are. An account-rules acceptance is unique per user and version.

Revision ID: f2a6c9d41e87
Revises: e8c4f1a27b63
Create Date: 2026-12-05 09:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "f2a6c9d41e87"
down_revision: str | None = "e8c4f1a27b63"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_KINDS = "'terms', 'data_processing', 'account_rules', 'privacy_notice', 'legal_notices'"


def upgrade() -> None:
    op.create_table(
        "document_versions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=30), nullable=False),
        sa.Column("language", sa.String(length=2), nullable=False),
        sa.Column("version", sa.String(length=40), nullable=False),
        sa.Column("material", sa.Boolean(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("file_name", sa.String(length=255), nullable=False),
        sa.Column("media_type", sa.String(length=255), nullable=False),
        sa.Column("storage_key", sa.String(length=64), nullable=False),
        sa.Column(
            "published_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(f"kind IN ({_KINDS})", name=op.f("ck_document_versions_kind")),
        sa.CheckConstraint("language IN ('en', 'fr')", name=op.f("ck_document_versions_language")),
        sa.CheckConstraint("size_bytes > 0", name=op.f("ck_document_versions_size_bytes_positive")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_versions")),
        sa.UniqueConstraint(
            "kind",
            "language",
            "version",
            name=op.f("uq_document_versions_kind_language_version"),
        ),
        sa.UniqueConstraint("storage_key", name=op.f("uq_document_versions_storage_key")),
    )
    op.create_index(
        "ix_document_versions_kind_language_published_at",
        "document_versions",
        ["kind", "language", "published_at"],
        unique=False,
    )
    op.create_table(
        "acceptances",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organisation_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("legal_entity", sa.JSON(), nullable=True),
        sa.Column("authority_statement", sa.Text(), nullable=True),
        sa.Column("document_version_ids", postgresql.ARRAY(sa.Uuid()), nullable=False),
        sa.Column("language", sa.String(length=2), nullable=False),
        sa.Column(
            "accepted_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "kind IN ('organisation', 'account_rules')", name=op.f("ck_acceptances_kind")
        ),
        sa.CheckConstraint("language IN ('en', 'fr')", name=op.f("ck_acceptances_language")),
        sa.CheckConstraint(
            "cardinality(document_version_ids) > 0",
            name=op.f("ck_acceptances_document_version_ids"),
        ),
        sa.ForeignKeyConstraint(
            ["organisation_id"],
            ["organisations.id"],
            name=op.f("fk_acceptances_organisation_id_organisations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_acceptances_user_id_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_acceptances")),
    )
    op.create_index(
        op.f("ix_acceptances_organisation_id"), "acceptances", ["organisation_id"], unique=False
    )
    op.create_index(op.f("ix_acceptances_user_id"), "acceptances", ["user_id"], unique=False)
    op.create_index(
        "ix_acceptances_organisation_id_accepted_at",
        "acceptances",
        ["organisation_id", "accepted_at"],
        unique=False,
    )
    op.create_index(
        "uq_acceptances_account_rules_user_versions",
        "acceptances",
        ["user_id", "document_version_ids"],
        unique=True,
        postgresql_where=sa.text("kind = 'account_rules'"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_acceptances_account_rules_user_versions",
        table_name="acceptances",
        postgresql_where=sa.text("kind = 'account_rules'"),
    )
    op.drop_index("ix_acceptances_organisation_id_accepted_at", table_name="acceptances")
    op.drop_index(op.f("ix_acceptances_user_id"), table_name="acceptances")
    op.drop_index(op.f("ix_acceptances_organisation_id"), table_name="acceptances")
    op.drop_table("acceptances")
    op.drop_index("ix_document_versions_kind_language_published_at", table_name="document_versions")
    op.drop_table("document_versions")
