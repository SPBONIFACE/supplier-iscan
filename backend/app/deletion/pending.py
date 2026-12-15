"""New work is refused while a deletion of the organisation's data is pending (#43, owner decision
6, 15 Dec 2026): `POST /runs` (under the organisation's row lock, with the limits) and
`POST /identity-sessions` answer 409 `deletion_pending`, so that nothing started a second later
survives the deletion.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import DeletionPendingError
from app.models import DataDeletionRequest


def pending_request_id(db: Session, organisation_id: uuid.UUID) -> uuid.UUID | None:
    return db.scalar(
        select(DataDeletionRequest.id)
        .where(
            DataDeletionRequest.organisation_id == organisation_id,
            DataDeletionRequest.status == "pending",
        )
        .order_by(DataDeletionRequest.requested_at.desc())
        .limit(1)
    )


def refuse_while_deletion_pending(db: Session, organisation_id: uuid.UUID) -> None:
    """Raises DeletionPendingError (409) when a request of the organisation is pending."""
    request_id = pending_request_id(db, organisation_id)
    if request_id is not None:
        raise DeletionPendingError(request_id)
