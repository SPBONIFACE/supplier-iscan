"""The queue job that runs a request to delete the organisation's data (#43).

`POST /organisation/data-deletion` records a `pending` `DataDeletionRequest` and queues this job
(`DELETION_JOB`, payload `{"request_id"}`) on the #13 queue; the deletion never runs in the
request. The job calls `delete_organisation_data`; each step adds its counts to the request in
the step's own transaction, so a job that dies half-way and is claimed again ends with the full
counts. A failed attempt is retried until `MAX_ATTEMPTS`; then the request is `failed`, and a new
request completes the work (the deletion is idempotent). Logs carry ids, counts and error types.
"""

import logging
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import queue
from app.db import Database, utc_now
from app.deletion.data_classes import Counts
from app.deletion.service import Actor, delete_organisation_data
from app.models import DataDeletionRequest
from app.runs.stages import LeaseLost
from app.telemetry import TRACEPARENT, context_from_traceparent, span

logger = logging.getLogger(__name__)

DELETION_JOB: Final = "organisation_data_deletion"
MAX_ATTEMPTS: Final = 3


def _locked_request(db: Session, request_id: uuid.UUID) -> DataDeletionRequest | None:
    return db.scalar(
        select(DataDeletionRequest).where(DataDeletionRequest.id == request_id).with_for_update()
    )


def run_request(database: Database, request_id: uuid.UUID, beat: Callable[[], None]) -> bool:
    """Delete the organisation's data for a pending request and mark it `completed`. False when
    there is nothing to do (no such request, or it is no longer pending)."""
    with database.session() as db:
        request = db.get(DataDeletionRequest, request_id)
        if request is None or request.status != "pending":
            return False
        organisation_id, requested_by = request.organisation_id, request.requested_by

        def add_step(step_db: Session, step: Counts) -> None:
            row = _locked_request(step_db, request_id)
            if row is not None:
                counts = Counts.from_dict(row.counts)
                counts.merge(step)
                row.counts = counts.as_dict()

        delete_organisation_data(
            db,
            organisation_id,
            Actor(organisation_id, requested_by),
            "member",
            on_step=add_step,
            beat=beat,
        )
        row = _locked_request(db, request_id)
        if row is not None:
            row.status = "completed"
            row.counts = Counts.from_dict(row.counts).as_dict()
            row.completed_at = utc_now()
        db.commit()
        return True


def _mark_failed(database: Database, request_id: uuid.UUID) -> None:
    with database.session() as db:
        row = _locked_request(db, request_id)
        if row is not None and row.status == "pending":
            row.status = "failed"
            db.commit()


def process_job(
    database: Database,
    worker_id: str,
    lease: Any,
    now: Callable[[], datetime],
    job: queue.ClaimedJob,
) -> bool:
    """Run one claimed deletion job; retried, then the request is `failed`."""
    request_id = uuid.UUID(str(job.payload["request_id"]))

    def beat() -> None:
        with database.session() as db:
            if not queue.heartbeat(db, job.id, worker_id, lease, now()):
                raise LeaseLost

    with span(
        "job.process",
        {
            "iscan.job_kind": job.kind,
            "iscan.job_attempt": job.attempts,
            "iscan.deletion_request_id": str(request_id),
        },
        parent=context_from_traceparent(job.payload.get(TRACEPARENT)),
    ):
        try:
            if job.attempts > MAX_ATTEMPTS:
                raise RuntimeError("claimed too many times")
            run_request(database, request_id, beat)
        except LeaseLost:
            logger.warning("Deletion request %s: lease lost to another worker", request_id)
            return True
        except Exception as error:  # noqa: BLE001 - every failure is retried, then recorded
            logger.warning(
                "Deletion request %s: attempt %s failed (%s)",
                request_id,
                job.attempts,
                type(error).__name__,
            )
            if job.attempts < MAX_ATTEMPTS:
                with database.session() as db:
                    queue.retry(db, job.id, worker_id)
                return True
            _mark_failed(database, request_id)
            logger.error("Deletion request %s: failed after %s attempts", request_id, job.attempts)
            with database.session() as db:
                queue.finish(db, job.id, worker_id, now(), ok=False)
            return True
        logger.info("Deletion request %s: completed", request_id)
        with database.session() as db:
            queue.finish(db, job.id, worker_id, now())
        return True
