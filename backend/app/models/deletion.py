"""Requests to delete all the organisation's profile data (spec Data model: DataDeletionRequest;
F7, #43).

One row per request, written by `POST /organisation/data-deletion` and completed by the queue job
of `app.deletion.job`. It holds no supplier content: the requester, the status, the counts per
data class (`app.deletion.data_classes`) and the times.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.ownership import OrganisationOwned

DELETION_STATUSES = ("pending", "completed", "failed")


class DataDeletionRequest(OrganisationOwned, Base):
    __tablename__ = "data_deletion_requests"
    __table_args__ = (
        CheckConstraint(
            "status IN (" + ", ".join(repr(value) for value in DELETION_STATUSES) + ")",
            name="status",
        ),
        Index(
            "ix_data_deletion_requests_organisation_id_requested_at",
            "organisation_id",
            "requested_at",
        ),
    )

    requested_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    status: Mapped[str] = mapped_column(String(20), default="pending")
    # What the deletion removed, per data class (`Counts.as_dict`); null until it completes.
    counts: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
