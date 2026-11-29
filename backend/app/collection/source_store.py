"""The single source-storage function: the only writer of `Source.redacted_text`.

Redaction (#19) happens in `redact_for_storage`, the one place text passes before it is written:
emails, phone numbers and people's names become `[…]`, the active `person_name` suppression entries
are always redacted, and for a natural-person identity so are its confirmed name. If redaction
cannot run, `RedactionUnavailable` propagates: nothing is written, and the run pauses.
"""

import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import Database
from app.models import ProfileRun, Source, SupplierIdentity
from app.redaction import RedactionGate, gate_for
from app.redaction.detector import run_piece_cache

logger = logging.getLogger(__name__)

# Lifts the guard of `app.collection.stage.ensure_collection_allowed` (#18): storage redacts.
REDACTION_WIRED = True


@dataclass(frozen=True)
class SourceRecord:
    url: str
    fetched_at: datetime
    content_type: str
    text: str
    author: str | None = None
    # For a PDF: the address of the page of the run that linked to it (stored before it).
    linked_from_url: str | None = None


@dataclass(frozen=True)
class IdentityRedaction:
    """What the run's identity adds to redaction: a natural person's name is always redacted,
    a company's legal name is protected from NER."""

    person_names: tuple[str, ...] = ()
    addresses: tuple[str, ...] = ()
    company_names: tuple[str, ...] = ()


def redact_for_storage(text: str, gate: RedactionGate, context: IdentityRedaction) -> str:
    """The text as it may be written: only `RedactedText` ever reaches `Source.redacted_text`."""
    redacted = gate.redact(
        text,
        person_names=context.person_names,
        addresses=context.addresses,
        company_names=context.company_names,
    )
    return redacted.text


def identity_redaction(db: Session, run_id: uuid.UUID) -> IdentityRedaction:
    identity = db.scalar(
        select(SupplierIdentity)
        .join(ProfileRun, ProfileRun.identity_id == SupplierIdentity.id)
        .where(ProfileRun.id == run_id)
    )
    if identity is None:
        return IdentityRedaction()
    if identity.natural_person:
        addresses = (identity.registered_address,) if identity.registered_address else ()
        return IdentityRedaction(person_names=(identity.legal_name,), addresses=addresses)
    # The group's name is protected like the entity's: it must survive in the text (#195).
    names = (identity.legal_name, *((identity.group_name,) if identity.group_name else ()))
    return IdentityRedaction(company_names=names)


def store_source(
    database: Database,
    run_id: uuid.UUID,
    organisation_id: uuid.UUID,
    record: SourceRecord,
    skip_redacted: Callable[[str], bool] | None = None,
) -> uuid.UUID | None:
    """Store a source of the run; storing the same URL again replaces it (a resumed stage).

    `skip_redacted` (the targeted search for empty fields, #191): when it returns True for the
    redacted text, nothing is written and None is returned. The run's stored texts are redacted,
    so a page identical to one of them is recognised only once redacted."""
    gate = gate_for(database)
    with database.session() as db:
        context = identity_redaction(db, run_id)
    # Redacted before anything is written; a failure raises before the row is touched. Redaction
    # can take a minute on a long text: no database session (no connection, no transaction) is
    # held meanwhile (#52, deployment findings).
    started = time.monotonic()
    # The model spans of a piece already read in this run (menus, footers) are reused (#196).
    with run_piece_cache(run_id):
        text = redact_for_storage(record.text, gate, context)
    logger.info(
        "Redacted a source of %d characters in %.1f s", len(record.text), time.monotonic() - started
    )
    if skip_redacted is not None and skip_redacted(text):
        logger.info("Not stored: the text is identical to a source already stored")
        return None
    with run_piece_cache(run_id):
        author = redact_for_storage(record.author, gate, context)[:300] if record.author else None
    with database.session() as db:
        row = db.scalar(select(Source).where(Source.run_id == run_id, Source.url == record.url))
        if row is None:
            row = Source(run_id=run_id, organisation_id=organisation_id, url=record.url)
            db.add(row)
        row.fetched_at = record.fetched_at
        row.content_type = record.content_type[:100]
        row.redacted_text = text
        row.author = author
        # The page that linked to a PDF, when that page was stored (a page with no text is not).
        row.linked_from_source_id = (
            db.scalar(
                select(Source.id).where(
                    Source.run_id == run_id, Source.url == record.linked_from_url
                )
            )
            if record.linked_from_url
            else None
        )
        db.commit()
        return row.id
