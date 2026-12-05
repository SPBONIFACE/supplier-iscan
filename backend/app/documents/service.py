"""Queries on the published document versions and their stored contents (#41).

The current version of a kind in a language is the newest one published (`published_at`). A newer
version replaces it as current whether or not it is `material`; `material` only decides whether
earlier acceptances stop counting (`app.acceptances.rules`).

The bytes of a version are in `document_contents` (owner decision, 5 Dec 2026), checked against the
recorded SHA-256 every time they are read, so that a damaged content is never served as the
published one.
"""

import hashlib
import logging
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import DocumentContent, DocumentVersion

logger = logging.getLogger(__name__)


class ContentUnavailable(Exception):
    """A version's content is missing or does not match its recorded hash. The message never
    contains the content."""


def content_hash(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def current_version(db: Session, kind: str, language: str) -> DocumentVersion | None:
    return db.scalar(
        select(DocumentVersion)
        .where(DocumentVersion.kind == kind, DocumentVersion.language == language)
        .order_by(DocumentVersion.published_at.desc(), DocumentVersion.id.desc())
        .limit(1)
    )


def all_versions(db: Session) -> Sequence[DocumentVersion]:
    """Every version, grouped by kind and language, newest first within each group."""
    return db.scalars(
        select(DocumentVersion).order_by(
            DocumentVersion.kind,
            DocumentVersion.language,
            DocumentVersion.published_at.desc(),
            DocumentVersion.id.desc(),
        )
    ).all()


def stored_content(db: Session, version: DocumentVersion) -> bytes:
    """The exact bytes of a version, checked against its recorded SHA-256."""
    content = db.scalar(
        select(DocumentContent.content).where(DocumentContent.document_version_id == version.id)
    )
    if content is None:
        logger.error("Document version %s has no stored content", version.id)
        raise ContentUnavailable("document content is missing")
    if content_hash(content) != version.content_hash:
        logger.error("Document version %s does not match its recorded hash", version.id)
        raise ContentUnavailable("document content does not match its hash")
    return bytes(content)
