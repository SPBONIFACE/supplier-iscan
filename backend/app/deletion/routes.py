"""/organisation/data-deletion (openapi.yaml, tag `organisation`; #43).

Any member may preview, request and follow a deletion of all the organisation's profile data. The
deletion runs as a queue job (`app.deletion.job`), never in the request. Every endpoint depends on
`DeletionScoped`: 403 `members_only` for a hosted administrator, and nothing else, so that a member
can delete while an acceptance is pending and after access has ended. A request holds no supplier
content; the organisation is always the session's.
"""

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app import queue
from app.db import DbSession
from app.deletion.data_classes import Counts
from app.deletion.job import DELETION_JOB
from app.deletion.pending import refuse_while_deletion_pending
from app.deletion.service import preview_counts
from app.errors import InvalidField, not_found
from app.models import DataDeletionRequest, Organisation, User
from app.organisations.scope import DeletionScoped, OrganisationScope
from app.runs.wake import start_worker_after_response

router = APIRouter(prefix="/organisation/data-deletion", tags=["organisation"])

NAME_MISMATCH = "Type the organisation's name exactly as shown to confirm."


class DataDeletionCountsOut(BaseModel):
    """Mirrors components/schemas/DataDeletionCounts."""

    model_config = ConfigDict(extra="forbid")

    profiles: int
    source_documents: int
    facts: int
    assessment_statements: int
    buyer_inputs: int
    identity_chats: int


class DataDeletionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    organisation_name: str = Field(min_length=1, max_length=200)


class DataDeletionRequestOut(BaseModel):
    """Mirrors components/schemas/DataDeletionRequest."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    status: Literal["pending", "completed", "failed"]
    requested_by: uuid.UUID | None
    requested_by_email: str | None
    requested_at: datetime
    completed_at: datetime | None
    counts: DataDeletionCountsOut | None


def _counts_out(counts: Counts) -> DataDeletionCountsOut:
    return DataDeletionCountsOut.model_validate(counts.public())


def _request_out(
    db: DbSession, scope: OrganisationScope, row: DataDeletionRequest
) -> DataDeletionRequestOut:
    email = (
        db.scalar(
            select(User.email).where(
                User.id == row.requested_by, User.organisation_id == scope.organisation_id
            )
        )
        if row.requested_by is not None
        else None
    )
    completed = row.status == "completed"
    return DataDeletionRequestOut(
        id=row.id,
        status=row.status,  # type: ignore[arg-type]  # constrained by the table
        requested_by=row.requested_by,
        requested_by_email=email,
        requested_at=row.requested_at,
        completed_at=row.completed_at if completed else None,
        counts=_counts_out(Counts.from_dict(row.counts)) if completed else None,
    )


@router.get("/preview", response_model=DataDeletionCountsOut)
def preview(scope: DeletionScoped, db: DbSession) -> DataDeletionCountsOut:
    return _counts_out(preview_counts(db, scope.organisation_id))


@router.post("", status_code=status.HTTP_202_ACCEPTED, response_model=DataDeletionRequestOut)
def request_deletion(
    body: DataDeletionCreate,
    scope: DeletionScoped,
    db: DbSession,
    request: Request,
    background: BackgroundTasks,
) -> DataDeletionRequestOut:
    # The organisation row is locked as for a run start (`reserve_run_slot`): a run is either
    # started before the request (and deleted by it) or refused with 409.
    organisation = db.scalar(
        select(Organisation).where(Organisation.id == scope.organisation_id).with_for_update()
    )
    if organisation is None:  # a user always has an organisation; kept as the generic 404
        raise not_found()
    if body.organisation_name != organisation.name:
        raise InvalidField("organisation_name", NAME_MISMATCH)
    refuse_while_deletion_pending(db, scope.organisation_id)
    row = scope.new(DataDeletionRequest, requested_by=scope.principal.user_id, status="pending")
    db.add(row)
    db.flush()
    queue.enqueue(db, DELETION_JOB, {"request_id": str(row.id)})
    db.commit()
    start_worker_after_response(background, request.app.state.settings)
    db.refresh(row)
    return _request_out(db, scope, row)


@router.get("/latest", response_model=DataDeletionRequestOut)
def latest(scope: DeletionScoped, db: DbSession) -> DataDeletionRequestOut:
    row = db.scalar(
        scope.select(DataDeletionRequest)
        .order_by(DataDeletionRequest.requested_at.desc(), DataDeletionRequest.id.desc())
        .limit(1)
    )
    if row is None:
        raise not_found()
    return _request_out(db, scope, row)


@router.get("/{id}", response_model=DataDeletionRequestOut)
def get_request(id: str, scope: DeletionScoped, db: DbSession) -> DataDeletionRequestOut:
    return _request_out(db, scope, scope.get(db, DataDeletionRequest, id))
