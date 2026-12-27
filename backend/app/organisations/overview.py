"""What the administrator sees of the organisations (#48, part 1; spec Flow 2, F7).

Counts, costs, emails and dates only: nothing here reads a supplier name or any profile content.
The counts are grouped queries, one per measure, whatever the number of organisations.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.sql import Select

from app.models import LlmUsage, ProfileRun, User

ERROR_WINDOW = timedelta(days=7)


@dataclass(frozen=True)
class Counts:
    members: int = 0
    profiles_used: int = 0
    cost_month: Decimal = Decimal(0)
    errors: int = 0


def month_start(now: datetime) -> datetime:
    """The start of the current UTC month, as for the monthly spend cap."""
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def money(amount: Decimal | int | None) -> str:
    """EUR as a plain decimal string (never in exponent form)."""
    return format(Decimal(amount or 0), "f")


def error_condition(now: datetime) -> ColumnElement[bool]:
    """Runs that failed in the last 7 x 24 hours, and runs paused now (a pause has no time)."""
    return or_(
        and_(ProfileRun.status == "failed", ProfileRun.finished_at >= now - ERROR_WINDOW),
        ProfileRun.status == "paused",
    )


def _per_organisation(
    db: Session, query: Select[Any], column: Any, organisation_id: uuid.UUID | None
) -> dict[uuid.UUID, Any]:
    if organisation_id is not None:
        query = query.where(column == organisation_id)
    return {row[0]: row[1] for row in db.execute(query.group_by(column)).all()}


def organisation_counts(
    db: Session, now: datetime, organisation_id: uuid.UUID | None = None
) -> dict[uuid.UUID, Counts]:
    """Counts by organisation; an organisation with nothing to count is absent (`Counts()`)."""
    members = _per_organisation(
        db, select(User.organisation_id, func.count()), User.organisation_id, organisation_id
    )
    used = _per_organisation(
        db,
        select(ProfileRun.organisation_id, func.count()).where(
            ProfileRun.counts_against_quota.is_(True)
        ),
        ProfileRun.organisation_id,
        organisation_id,
    )
    cost = _per_organisation(
        db,
        select(LlmUsage.organisation_id, func.sum(LlmUsage.cost)).where(
            LlmUsage.created_at >= month_start(now)
        ),
        LlmUsage.organisation_id,
        organisation_id,
    )
    errors = _per_organisation(
        db,
        select(ProfileRun.organisation_id, func.count()).where(error_condition(now)),
        ProfileRun.organisation_id,
        organisation_id,
    )
    return {
        key: Counts(
            members=members.get(key, 0),
            profiles_used=used.get(key, 0),
            cost_month=cost.get(key, Decimal(0)),
            errors=errors.get(key, 0),
        )
        for key in {*members, *used, *cost, *errors}
    }


def total_cost(db: Session, organisation_id: uuid.UUID) -> Decimal:
    total = db.scalar(
        select(func.sum(LlmUsage.cost)).where(LlmUsage.organisation_id == organisation_id)
    )
    return Decimal(total or 0)


def runs_this_month(db: Session, now: datetime) -> tuple[int, int]:
    """Runs started this UTC month, and how many of them ended in "insufficient sources"."""
    row = db.execute(
        select(
            func.count(),
            func.count().filter(ProfileRun.status == "insufficient_sources"),
        )
        .select_from(ProfileRun)
        .where(ProfileRun.created_at >= month_start(now))
    ).one()
    return row[0], row[1]
