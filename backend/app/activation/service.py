"""Queries and state changes of the organisation acceptance (#41; spec F7, Flow 2 step 2).

The organisation documents are `terms` and `data_processing` (owner decision, 27 Oct 2026). The
current set in a language is the newest version of each (`app.documents.service`).

Renewal: publishing a new `terms` or `data_processing` version flagged `material` in a language
puts every `active` organisation whose latest organisation acceptance is in that language in the
status `acceptance_renewal_required`, in the publication's transaction (`require_renewal`). As for
the account-use rules (#41 part 1), a material version in another language asks nothing.

Publishing an organisation document and confirming an activation take the same transaction-level
advisory lock (`lock_organisation_documents`), so that they run one after the other: a
confirmation either sees the new version (and answers 409 with the current ids) or is recorded
before it (and the publication then asks the organisation to renew).
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import and_, exists, or_, select, text, update
from sqlalchemy.orm import Session

from app.activation.state import ACTIVE, RENEWAL_REQUIRED
from app.auth.passwords import normalise_email
from app.documents.service import current_version
from app.models import Acceptance, DocumentVersion, Invitation, Organisation

ORGANISATION_DOCUMENTS = ("terms", "data_processing")
ORGANISATION = "organisation"

# Serialises publications of organisation documents and activations (PostgreSQL advisory lock,
# released at the end of the transaction). Any constant distinct from the startup lock.
_ORGANISATION_DOCUMENTS_LOCK_KEY = 0x5157_4E29


def lock_organisation_documents(db: Session) -> None:
    db.execute(
        text("SELECT pg_advisory_xact_lock(:key)"), {"key": _ORGANISATION_DOCUMENTS_LOCK_KEY}
    )


def representative_email(db: Session, organisation_id: uuid.UUID, now: datetime) -> str | None:
    """The email of the organisation's representative (owner decision, 11 Dec 2026, option A):
    the one on its earliest invitation that is neither revoked nor expired unused (a used
    invitation counts as live). None when there is no such invitation. Emails are stored
    normalised (lower-cased, trimmed) on invitations and users alike."""
    live = and_(
        Invitation.revoked_at.is_(None),
        or_(Invitation.used_at.is_not(None), Invitation.expires_at > now),
    )
    return db.scalar(
        select(Invitation.email)
        .where(Invitation.organisation_id == organisation_id, live)
        .order_by(Invitation.created_at, Invitation.id)
        .limit(1)
    )


def is_representative(db: Session, organisation_id: uuid.UUID, email: str, now: datetime) -> bool:
    representative = representative_email(db, organisation_id, now)
    return representative is not None and representative == normalise_email(email)


def current_set(db: Session, language: str) -> list[tuple[str, DocumentVersion | None]]:
    """The current version of each organisation document in `language` (None when unpublished)."""
    return [(kind, current_version(db, kind, language)) for kind in ORGANISATION_DOCUMENTS]


def latest_acceptance(db: Session, organisation_id: uuid.UUID) -> Acceptance | None:
    return db.scalar(
        select(Acceptance)
        .where(Acceptance.organisation_id == organisation_id, Acceptance.kind == ORGANISATION)
        .order_by(Acceptance.accepted_at.desc(), Acceptance.id.desc())
        .limit(1)
    )


def accepted_versions(db: Session, acceptance: Acceptance) -> list[DocumentVersion]:
    """The versions of an acceptance, in the order it recorded them."""
    rows = db.scalars(
        select(DocumentVersion).where(DocumentVersion.id.in_(acceptance.document_version_ids))
    ).all()
    by_id = {row.id: row for row in rows}
    return [
        by_id[version_id] for version_id in acceptance.document_version_ids if version_id in by_id
    ]


def require_renewal(db: Session, language: str) -> Sequence[uuid.UUID]:
    """After a material organisation document in `language`: every active organisation whose
    latest acceptance is in that language must accept again. Returns their ids."""
    latest_language = (
        select(Acceptance.language)
        .where(Acceptance.organisation_id == Organisation.id, Acceptance.kind == ORGANISATION)
        .order_by(Acceptance.accepted_at.desc(), Acceptance.id.desc())
        .limit(1)
        .correlate(Organisation)
        .scalar_subquery()
    )
    return db.scalars(
        update(Organisation)
        .where(Organisation.status == ACTIVE, latest_language == language)
        .values(status=RENEWAL_REQUIRED)
        .returning(Organisation.id)
        .execution_options(synchronize_session=False)
    ).all()


@dataclass(frozen=True)
class ChangedDocument:
    kind: str
    accepted: DocumentVersion
    current: DocumentVersion


def changed_documents(db: Session, acceptance: Acceptance) -> list[ChangedDocument]:
    """The documents of an acceptance for which a material version was published later, in the
    language of the version accepted, with the current version in that language."""
    changed: list[ChangedDocument] = []
    for accepted in accepted_versions(db, acceptance):
        if accepted.kind not in ORGANISATION_DOCUMENTS:
            continue
        later_material = exists().where(
            DocumentVersion.kind == accepted.kind,
            DocumentVersion.language == accepted.language,
            DocumentVersion.material.is_(True),
            DocumentVersion.published_at > accepted.published_at,
        )
        if not db.scalar(select(later_material)):
            continue
        current = current_version(db, accepted.kind, accepted.language)
        if current is not None:
            changed.append(ChangedDocument(accepted.kind, accepted, current))
    return changed
