"""Queries on the published document versions (#41).

The current version of a kind in a language is the newest one published (`published_at`). A newer
version replaces it as current whether or not it is `material`; `material` only decides whether
earlier acceptances stop counting (`app.acceptances.rules`).
"""

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import DocumentVersion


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
