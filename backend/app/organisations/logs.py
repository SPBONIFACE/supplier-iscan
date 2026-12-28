"""The usage log and the runs in error, as the administrator reads them (#48, part 2).

Ids, codes, emails, times and costs only: nothing here reads a supplier name or any profile
content, nor an exception or pause text. Pages are keyset pages on (time, id), newest first.
"""

import base64
import binascii
import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import Uuid, case, cast, func, literal, null, select, tuple_, union_all
from sqlalchemy.orm import Session

from app.models import LlmUsage, Organisation, ProfileRun, ProviderSetting, UsageEvent, User
from app.organisations.overview import error_condition

PAGE_SIZE = 50

Position = tuple[datetime, uuid.UUID]


class InvalidCursor(ValueError):
    """Not a cursor this server gave."""


def encode_cursor(position: Position) -> str:
    at, row_id = position
    raw = json.dumps([at.isoformat(), str(row_id)]).encode()
    return base64.urlsafe_b64encode(raw).decode()


def decode_cursor(cursor: str) -> Position:
    try:
        parts = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
        # A list of two strings only: an object of two keys would unpack as well.
        if not isinstance(parts, list) or [type(part) for part in parts] != [str, str]:
            raise InvalidCursor
        at_text, id_text = parts
        at, row_id = datetime.fromisoformat(at_text), uuid.UUID(id_text)
    except (binascii.Error, ValueError, RecursionError):
        raise InvalidCursor from None
    if at.tzinfo is None:
        raise InvalidCursor
    return at, row_id


@dataclass(frozen=True)
class Page:
    rows: Sequence[Any]
    total: int
    next_cursor: str | None


def _page(db: Session, rows: Any, cursor: Position | None) -> Page:
    """One page of `rows`, a subquery with the columns `at` and `id`, and how many there are."""
    total = db.scalar(select(func.count()).select_from(rows)) or 0
    query = select(rows).order_by(rows.c.at.desc(), rows.c.id.desc()).limit(PAGE_SIZE + 1)
    if cursor is not None:
        query = query.where(
            tuple_(rows.c.at, rows.c.id) < tuple_(literal(cursor[0]), literal(cursor[1]))
        )
    found = db.execute(query).all()
    more = len(found) > PAGE_SIZE
    found = found[:PAGE_SIZE]
    next_cursor = encode_cursor((found[-1].at, found[-1].id)) if more else None
    return Page(found, total, next_cursor)


@dataclass(frozen=True)
class EventFilter:
    organisation_id: uuid.UUID | None = None
    email: str | None = None  # "contains", normalised as stored emails are
    kind: str | None = None
    first_day: date | None = None
    last_day: date | None = None  # included


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time(), UTC)


def usage_events(db: Session, wanted: EventFilter, cursor: Position | None) -> Page:
    """Logins and failed logins from the usage events; runs from the runs themselves, one row
    each at its start (their id is the run id); changes of the provider settings from their own
    records, which belong to no organisation."""
    logins = select(
        UsageEvent.id,
        UsageEvent.created_at.label("at"),
        UsageEvent.kind.label("kind"),
        UsageEvent.organisation_id,
        UsageEvent.user_id,
    ).where(UsageEvent.kind.in_(("login", "login_failed")))
    runs = select(
        ProfileRun.id,
        ProfileRun.created_at.label("at"),
        literal("run").label("kind"),
        ProfileRun.organisation_id,
        ProfileRun.created_by.label("user_id"),
    )
    changes = select(
        ProviderSetting.id,
        ProviderSetting.updated_at.label("at"),
        literal("provider_settings_changed").label("kind"),
        cast(null(), Uuid).label("organisation_id"),
        ProviderSetting.updated_by.label("user_id"),
    )
    events = union_all(logins, runs, changes).subquery()
    query = (
        select(
            events,
            Organisation.name.label("organisation_name"),
            User.email.label("user_email"),
        )
        .outerjoin(Organisation, Organisation.id == events.c.organisation_id)
        .outerjoin(User, User.id == events.c.user_id)
    )
    if wanted.organisation_id is not None:
        query = query.where(events.c.organisation_id == wanted.organisation_id)
    if wanted.kind is not None:
        query = query.where(events.c.kind == wanted.kind)
    if wanted.email:
        query = query.where(User.email.contains(wanted.email, autoescape=True))
    if wanted.first_day is not None:
        query = query.where(events.c.at >= _midnight(wanted.first_day))
    if wanted.last_day is not None and wanted.last_day < date.max:
        query = query.where(events.c.at < _midnight(wanted.last_day + timedelta(days=1)))
    return _page(db, query.subquery(), cursor)


def run_details(db: Session, run_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, Any]:
    """Status, quota flag and cost of the runs of one page, in two queries."""
    if not run_ids:
        return {}
    costs: dict[uuid.UUID, Decimal] = {
        row[0]: row[1]
        for row in db.execute(
            select(LlmUsage.run_id, func.sum(LlmUsage.cost))
            .where(LlmUsage.run_id.in_(run_ids))
            .group_by(LlmUsage.run_id)
        ).all()
    }
    rows = db.execute(
        select(ProfileRun.id, ProfileRun.status, ProfileRun.counts_against_quota).where(
            ProfileRun.id.in_(run_ids)
        )
    ).all()
    return {
        row.id: (row.status, row.counts_against_quota, costs.get(row.id, Decimal(0)))
        for row in rows
    }


def setting_changes(db: Session, change_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, Any]:
    """Role, previous and new configuration ids of the changes of one page, in one query."""
    if not change_ids:
        return {}
    rows = db.execute(
        select(
            ProviderSetting.id,
            ProviderSetting.role,
            ProviderSetting.previous_config_id,
            ProviderSetting.provider_config_id,
        ).where(ProviderSetting.id.in_(change_ids))
    ).all()
    return {row.id: row for row in rows}


def run_errors(
    db: Session, now: datetime, organisation_id: uuid.UUID | None, cursor: Position | None
) -> tuple[Page, int]:
    """The runs the error counts count (`error_condition`, the same code), and how many of them
    are paused for a configuration that is not approved."""
    # A failed run is dated by its end; a paused one by its pause, else placed by its start.
    at = case(
        (ProfileRun.status == "failed", ProfileRun.finished_at),
        else_=func.coalesce(ProfileRun.errored_at, ProfileRun.created_at),
    )
    query = (
        select(
            ProfileRun.id,
            at.label("at"),
            ProfileRun.status,
            ProfileRun.errored_at,
            ProfileRun.finished_at,
            ProfileRun.organisation_id,
            Organisation.name.label("organisation_name"),
            ProfileRun.error_provider,
            ProfileRun.error_config_id,
            ProfileRun.error_code,
        )
        .join(Organisation, Organisation.id == ProfileRun.organisation_id)
        .where(error_condition(now))
    )
    if organisation_id is not None:
        query = query.where(ProfileRun.organisation_id == organisation_id)
    rows = query.subquery()
    unapproved = db.scalar(
        select(func.count())
        .select_from(rows)
        .where(rows.c.status == "paused", rows.c.error_code == "configuration_not_approved")
    )
    return _page(db, rows, cursor), unapproved or 0
