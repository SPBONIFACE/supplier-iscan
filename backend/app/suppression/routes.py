"""Suppression-list endpoints (openapi.yaml, tag `admin`; spec Data protection, Suppression list).

    GET    /admin/suppression-entries            the active entries, newest first
    POST   /admin/suppression-entries            add a domain or a person name
    GET    /admin/suppression-entries/history    every addition and removal, newest first
    DELETE /admin/suppression-entries/{id}       remove an entry (mandatory reason)
    GET    /admin/suppression-entries/{id}/status  the job that applies it to existing profiles

Administrator only: 401 without a session, 403 for a member. Nothing here reads profile content.
Entry values are personal data for `person_name`: no log line, exception or telemetry attribute
ever carries a value or a reason, only the entry id and its kind.
"""

import logging
import uuid
from datetime import datetime
from typing import Annotated, Final, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import queue
from app.auth.dependencies import AdministratorPrincipal, require_administrator
from app.db import DbSession, utc_now
from app.errors import InvalidField, not_found, parse_resource_id
from app.models import SuppressionEntry, User
from app.runs.wake import start_worker_after_response
from app.settings_dependency import CurrentSettings
from app.suppression.domains import MalformedDomain, normalise_domain
from app.suppression.job import SUPPRESSION_JOB
from app.suppression.names import clean_name, name_key

logger = logging.getLogger(__name__)

ALREADY_LISTED: Final = "This value is already on the suppression list."
# Additions take this transaction-level advisory lock, so that two equal additions made at the same
# moment are checked one after the other: one is added, the other gets 409. Released at commit.
_ADD_LOCK: Final = 46_046

router = APIRouter(
    prefix="/admin/suppression-entries",
    tags=["admin"],
    dependencies=[Depends(require_administrator)],
)

Kind = Literal["domain", "person_name"]
Value = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class SuppressionEntryCreate(BaseModel):
    """Mirrors components/schemas/SuppressionEntryCreate."""

    model_config = ConfigDict(extra="forbid")

    kind: Kind
    value: Value
    reason: Reason


class SuppressionEntryRemoval(BaseModel):
    """Mirrors components/schemas/SuppressionEntryRemoval."""

    model_config = ConfigDict(extra="forbid")

    reason: Reason


class SuppressionEntryOut(BaseModel):
    """Mirrors components/schemas/SuppressionEntry."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    kind: Kind
    value: str
    reason: str | None
    requested_at: datetime | None
    added_by: uuid.UUID | None
    added_by_email: str | None


class SuppressionEntryList(BaseModel):
    """Mirrors components/schemas/SuppressionEntryList."""

    model_config = ConfigDict(extra="forbid")

    items: list[SuppressionEntryOut]


class SuppressionEntryStatusOut(BaseModel):
    """Mirrors components/schemas/SuppressionEntryStatus."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["pending", "completed", "failed"]
    profiles_affected: int | None


class SuppressionEventOut(BaseModel):
    """Mirrors components/schemas/SuppressionEvent."""

    model_config = ConfigDict(extra="forbid")

    entry_id: uuid.UUID
    action: Literal["added", "removed"]
    kind: Kind
    value: str
    reason: str | None
    at: datetime | None
    by: uuid.UUID | None
    by_email: str | None


class SuppressionHistory(BaseModel):
    """Mirrors components/schemas/SuppressionHistory."""

    model_config = ConfigDict(extra="forbid")

    items: list[SuppressionEventOut]


def _emails(db: Session, user_ids: set[uuid.UUID | None]) -> dict[uuid.UUID, str]:
    ids = {user_id for user_id in user_ids if user_id is not None}
    if not ids:
        return {}
    return dict(db.execute(select(User.id, User.email).where(User.id.in_(ids))).tuples().all())


def _entry_out(entry: SuppressionEntry, emails: dict[uuid.UUID, str]) -> SuppressionEntryOut:
    return SuppressionEntryOut.model_validate(
        {
            "id": entry.id,
            "kind": entry.kind,
            "value": entry.value,
            "reason": entry.reason,
            "requested_at": entry.requested_at,
            "added_by": entry.added_by,
            "added_by_email": emails.get(entry.added_by) if entry.added_by else None,
        }
    )


def _stored_value(kind: str, raw: str) -> str:
    if kind == "domain":
        try:
            return normalise_domain(raw)
        except MalformedDomain:
            raise InvalidField("value", "Value is not a valid domain.") from None
    return clean_name(raw)


def _is_listed(db: Session, kind: str, value: str) -> bool:
    """Whether an active entry of this kind has the same value after normalisation."""
    active = db.scalars(
        select(SuppressionEntry.value).where(
            SuppressionEntry.kind == kind, SuppressionEntry.removed_at.is_(None)
        )
    )
    if kind == "domain":
        return any(existing == value for existing in active)
    key = name_key(value)
    return any(name_key(existing) == key for existing in active)


@router.get("", response_model=SuppressionEntryList)
def list_entries(db: DbSession) -> SuppressionEntryList:
    entries = list(
        db.scalars(
            select(SuppressionEntry)
            .where(SuppressionEntry.removed_at.is_(None))
            .order_by(
                SuppressionEntry.requested_at.desc().nulls_last(),
                SuppressionEntry.created_at.desc(),
                SuppressionEntry.id,
            )
        )
    )
    emails = _emails(db, {entry.added_by for entry in entries})
    return SuppressionEntryList(items=[_entry_out(entry, emails) for entry in entries])


@router.post("", status_code=status.HTTP_201_CREATED, response_model=SuppressionEntryOut)
def add_entry(
    body: SuppressionEntryCreate,
    db: DbSession,
    principal: AdministratorPrincipal,
    background: BackgroundTasks,
    settings: CurrentSettings,
) -> SuppressionEntryOut:
    value = _stored_value(body.kind, body.value)
    db.execute(select(func.pg_advisory_xact_lock(_ADD_LOCK)))
    if _is_listed(db, body.kind, value):
        db.rollback()  # releases the lock
        raise HTTPException(status.HTTP_409_CONFLICT, detail=ALREADY_LISTED)
    entry = SuppressionEntry(
        kind=body.kind,
        value=value,
        reason=body.reason,
        requested_at=utc_now(),
        added_by=principal.user_id,
        redaction_status="pending",
    )
    db.add(entry)
    db.flush()
    # Existing profiles are changed by a job on the queue, never in this request; the job is
    # committed with the entry, so the worker always finds both.
    queue.enqueue(db, SUPPRESSION_JOB, {"entry_id": str(entry.id)})
    db.commit()
    start_worker_after_response(background, settings)
    logger.info("Suppression entry %s added (%s)", entry.id, entry.kind)
    return _entry_out(entry, {principal.user_id: principal.email})


@router.get("/{id}/status", response_model=SuppressionEntryStatusOut)
def entry_status(id: str, db: DbSession) -> SuppressionEntryStatusOut:
    """Only the state and the count: no supplier, fact, quote or organisation."""
    entry = db.get(SuppressionEntry, parse_resource_id(id))
    if entry is None:
        raise not_found()
    state = entry.redaction_status or "pending"
    return SuppressionEntryStatusOut.model_validate(
        {
            "status": state,
            "profiles_affected": (
                entry.redaction_profiles_affected if state == "completed" else None
            ),
        }
    )


@router.get("/history", response_model=SuppressionHistory)
def history(db: DbSession) -> SuppressionHistory:
    entries = list(db.scalars(select(SuppressionEntry)))
    emails = _emails(db, {user for entry in entries for user in (entry.added_by, entry.removed_by)})
    events: list[SuppressionEventOut] = []
    for entry in entries:
        events.append(
            SuppressionEventOut(
                entry_id=entry.id,
                action="added",
                kind=entry.kind,  # type: ignore[arg-type]
                value=entry.value,
                reason=entry.reason,
                at=entry.requested_at or entry.created_at,
                by=entry.added_by,
                by_email=emails.get(entry.added_by) if entry.added_by else None,
            )
        )
        if entry.removed_at is not None:
            events.append(
                SuppressionEventOut(
                    entry_id=entry.id,
                    action="removed",
                    kind=entry.kind,  # type: ignore[arg-type]
                    value=entry.value,
                    reason=entry.removal_reason,
                    at=entry.removed_at,
                    by=entry.removed_by,
                    by_email=emails.get(entry.removed_by) if entry.removed_by else None,
                )
            )
    # Newest first; at the same instant a removal is listed before its addition.
    events.sort(key=lambda event: (event.at is not None, event.at, event.action == "removed"))
    events.reverse()
    return SuppressionHistory(items=events)


@router.delete("/{id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def remove_entry(
    id: str, body: SuppressionEntryRemoval, db: DbSession, principal: AdministratorPrincipal
) -> Response:
    """Future runs only: nothing already redacted is restored, and no job is queued."""
    entry_id = parse_resource_id(id)
    entry = db.scalar(
        select(SuppressionEntry).where(SuppressionEntry.id == entry_id).with_for_update()
    )
    if entry is None or entry.removed_at is not None:
        raise not_found()
    entry.removed_at = utc_now()
    entry.removed_by = principal.user_id
    entry.removal_reason = body.reason
    db.commit()
    logger.info("Suppression entry %s removed (%s)", entry.id, entry.kind)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
