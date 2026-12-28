"""The usage log and the errors list (openapi.yaml, tag `admin`; spec F7; #48, part 2).

    POST /admin/usage-events/search   search the usage log (a POST: the email typed is in no URL)
    GET  /admin/errors                the runs failed in the last 7 days, and paused now

Administrator only; read-only; never cached. Nothing typed in a filter is logged.
"""

import uuid
from datetime import date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select

from app.auth.dependencies import require_administrator
from app.auth.passwords import normalise_email
from app.db import DbSession, utc_now
from app.errors import InvalidField
from app.invitations.routes import NO_NUL, NO_STORE
from app.models import Organisation
from app.organisations import logs, overview
from app.runs.error_codes import ErrorCode

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_administrator)])

# components/schemas/RunStatus
RunStatus = Literal[
    "queued",
    "running",
    "paused",
    "stopped",
    "failed",
    "insufficient_sources",
    "partial",
    "completed",
]
Cursor = Annotated[str, StringConstraints(max_length=200)]


class UsageEventSearch(BaseModel):
    """Mirrors components/schemas/UsageEventSearch."""

    model_config = ConfigDict(extra="forbid")

    organisation_id: uuid.UUID | None = None
    email: Annotated[str, StringConstraints(max_length=320, pattern=NO_NUL)] | None = None
    kind: Literal["run", "login", "login_failed", "provider_settings_changed"] | None = None
    first_day: date | None = Field(None, alias="from")
    last_day: date | None = Field(None, alias="to")
    cursor: Cursor | None = None


class UsageEventOut(BaseModel):
    """Mirrors components/schemas/UsageEvent."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    time: datetime
    kind: Literal["run", "login", "login_failed", "provider_settings_changed"]
    organisation_id: uuid.UUID | None
    organisation_name: str | None
    user_email: str | None
    run_id: uuid.UUID | None
    run_status: RunStatus | None
    run_counted: bool | None
    run_cost_eur: str | None
    failure: Literal["wrong_password", "unknown_account"] | None
    role: Literal["retrieval", "structuring"] | None
    previous_config_id: str | None
    new_config_id: str | None


class UsageEventPage(BaseModel):
    """Mirrors components/schemas/UsageEventPage."""

    model_config = ConfigDict(extra="forbid")

    events: list[UsageEventOut]
    total: int
    next_cursor: str | None


class RunErrorOut(BaseModel):
    """Mirrors components/schemas/RunError."""

    model_config = ConfigDict(extra="forbid")

    run_id: uuid.UUID
    status: Literal["failed", "paused"]
    time: datetime | None
    organisation_id: uuid.UUID
    organisation_name: str
    provider: str | None
    config_id: str | None
    code: ErrorCode | None


class RunErrorPage(BaseModel):
    """Mirrors components/schemas/RunErrorPage."""

    model_config = ConfigDict(extra="forbid")

    errors: list[RunErrorOut]
    total: int
    next_cursor: str | None
    organisation_name: str | None
    unapproved_paused: int


def _position(cursor: str | None) -> logs.Position | None:
    if cursor is None:
        return None
    try:
        return logs.decode_cursor(cursor)
    except logs.InvalidCursor:
        raise InvalidField("cursor", "Cursor is not valid.") from None


@router.post("/usage-events/search", response_model=UsageEventPage)
def search_usage_events(
    body: UsageEventSearch, response: Response, db: DbSession
) -> UsageEventPage:
    if body.first_day and body.last_day and body.first_day > body.last_day:
        raise InvalidField("to", "To must not be before From.")
    wanted = logs.EventFilter(
        organisation_id=body.organisation_id,
        email=normalise_email(body.email) if body.email else None,
        kind=body.kind,
        first_day=body.first_day,
        last_day=body.last_day,
    )
    page = logs.usage_events(db, wanted, _position(body.cursor))
    runs = logs.run_details(db, [row.id for row in page.rows if row.kind == "run"])
    changes = logs.setting_changes(
        db, [row.id for row in page.rows if row.kind == "provider_settings_changed"]
    )
    events = []
    for row in page.rows:
        change = changes.get(row.id) if row.kind == "provider_settings_changed" else None
        run = runs.get(row.id) if row.kind == "run" else None
        failure = None
        if row.kind == "login_failed":
            failure = "unknown_account" if row.user_id is None else "wrong_password"
        events.append(
            UsageEventOut.model_validate(
                {
                    "id": row.id,
                    "time": row.at,
                    "kind": row.kind,
                    "organisation_id": row.organisation_id,
                    "organisation_name": row.organisation_name,
                    "user_email": row.user_email,
                    "run_id": row.id if run else None,
                    "run_status": run[0] if run else None,
                    "run_counted": run[1] if run else None,
                    "run_cost_eur": overview.money(run[2]) if run else None,
                    "failure": failure,
                    "role": change.role if change else None,
                    "previous_config_id": change.previous_config_id if change else None,
                    "new_config_id": change.provider_config_id if change else None,
                }
            )
        )
    response.headers.update(NO_STORE)
    return UsageEventPage(events=events, total=page.total, next_cursor=page.next_cursor)


@router.get("/errors", response_model=RunErrorPage)
def list_run_errors(
    response: Response,
    db: DbSession,
    organisation_id: uuid.UUID | None = None,
    cursor: Cursor | None = None,
) -> RunErrorPage:
    position = _position(cursor)
    page, unapproved = logs.run_errors(db, utc_now(), organisation_id, position)
    name = None
    if organisation_id is not None:
        name = db.scalar(select(Organisation.name).where(Organisation.id == organisation_id))
    errors = [
        RunErrorOut.model_validate(
            {
                "run_id": row.id,
                "status": row.status,
                "time": row.finished_at if row.status == "failed" else row.errored_at,
                "organisation_id": row.organisation_id,
                "organisation_name": row.organisation_name,
                "provider": row.error_provider,
                "config_id": row.error_config_id,
                "code": row.error_code,
            }
        )
        for row in page.rows
    ]
    response.headers.update(NO_STORE)
    return RunErrorPage(
        errors=errors,
        total=page.total,
        next_cursor=page.next_cursor,
        organisation_name=name,
        unapproved_paused=unapproved,
    )
