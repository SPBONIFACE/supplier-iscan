"""Published documents and their acceptances (spec F7, Data model & ownership; #41).

A `DocumentVersion` row describes one immutable file; the file's bytes are in their own table,
`DocumentContent`, written in the same transaction (owner decision, 5 Dec 2026: the documents are
kept in PostgreSQL, not in a folder). The version row never carries the bytes, so that listing the
versions never loads a file. Rows are never updated or deleted by the application; the database
refuses any change or deletion of a stored content (trigger, migration a4c8e2f61b93). An
`Acceptance` is create-only (spec, Security model).
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.ownership import OrganisationOwned

DOCUMENT_KINDS = ("terms", "data_processing", "account_rules", "privacy_notice", "legal_notices")
DOCUMENT_LANGUAGES = ("en", "fr")
ACCEPTANCE_KINDS = ("organisation", "account_rules")
ACCOUNT_RULES = "account_rules"


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(value) for value in values)})"


class DocumentVersion(Base):
    """One published version of a document, in one language.

    `material` tells a material change (renewed acceptance) from an editorial one (owner decision,
    27 Oct 2026). `content_hash` is the SHA-256 of the stored file.
    """

    __tablename__ = "document_versions"
    __table_args__ = (
        CheckConstraint(_in("kind", DOCUMENT_KINDS), name="kind"),
        CheckConstraint(_in("language", DOCUMENT_LANGUAGES), name="language"),
        CheckConstraint("size_bytes > 0", name="size_bytes_positive"),
        UniqueConstraint(
            "kind", "language", "version", name="uq_document_versions_kind_language_version"
        ),
        Index(
            "ix_document_versions_kind_language_published_at", "kind", "language", "published_at"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(30))
    language: Mapped[str] = mapped_column(String(2))
    version: Mapped[str] = mapped_column(String(40))
    material: Mapped[bool] = mapped_column(Boolean)
    content_hash: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(Integer)
    file_name: Mapped[str] = mapped_column(String(255))
    media_type: Mapped[str] = mapped_column(String(255))
    published_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class DocumentContent(Base):
    """The exact bytes of one document version, stored once and never changed."""

    __tablename__ = "document_contents"
    __table_args__ = (CheckConstraint("octet_length(content) > 0", name="content_not_empty"),)

    document_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("document_versions.id"), primary_key=True
    )
    content: Mapped[bytes] = mapped_column(LargeBinary)


class Acceptance(OrganisationOwned, Base):
    """A recorded acceptance of exact document versions. Create-only.

    `account_rules`: one member accepts the account-use rules (one version). `organisation`: the
    representative accepts the organisation documents (#41, activation), with the legal entity and
    the authority statement shown. A user accepts a given account-rules version once (unique
    index), so that two submissions at the same moment leave one record.
    """

    __tablename__ = "acceptances"
    __table_args__ = (
        CheckConstraint(_in("kind", ACCEPTANCE_KINDS), name="kind"),
        CheckConstraint(_in("language", DOCUMENT_LANGUAGES), name="language"),
        CheckConstraint("cardinality(document_version_ids) > 0", name="document_version_ids"),
        Index(
            "uq_acceptances_account_rules_user_versions",
            "user_id",
            "document_version_ids",
            unique=True,
            postgresql_where=text("kind = 'account_rules'"),
        ),
        Index("ix_acceptances_organisation_id_accepted_at", "organisation_id", "accepted_at"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    legal_entity: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    authority_statement: Mapped[str | None] = mapped_column(Text)
    document_version_ids: Mapped[list[uuid.UUID]] = mapped_column(ARRAY(Uuid))
    language: Mapped[str] = mapped_column(String(2))
    accepted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
