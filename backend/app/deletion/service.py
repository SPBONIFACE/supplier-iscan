"""The deletion functions of #43 (spec F7: member-controlled deletion; Data protection).

`delete_profile` and `delete_organisation_data` take the caller's session and commit themselves,
like `app.queue`. They have no FastAPI dependency: a route, a queue job (`app.deletion.job`), the
end-of-access deletion and the retention jobs (#45) call them the same way. Both are idempotent
and resumable: what is already deleted is not counted again, and a second call completes what a
failed one left. Each returns its counts per data class (`Counts`), read from
`app.deletion.data_classes`, the one list the completeness scan of the tests reads too.

Concurrency. The run row is locked first (`FOR UPDATE`), then marked deleted, then its content is
deleted in the same transaction. The database refuses any new content row for a deleted run, and
its trigger locks the run row too (#43 migration), so a worker stage, a review, a buyer-input
write or a suppression job that writes at the same moment either commits first (and its row is
deleted here) or is refused. A queued, running or paused run is stopped: the worker finds it
`stopped` and ends without doing any work.

Logs and spans carry ids and counts only, never a supplier name, a domain or a URL.
"""

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, Literal

from sqlalchemy import delete, exists, func, or_, select
from sqlalchemy.orm import Session

from app.db import utc_now
from app.deletion.data_classes import IDENTITY_DATA, PROFILES, RUN_CONTENT, Counts
from app.models import IdentitySession, ProfileRun, SupplierIdentity, UsageEvent
from app.models.runs import FINISHED_STATUSES
from app.runs.error_codes import clear_fault
from app.telemetry import span

logger = logging.getLogger(__name__)

DeletionOrigin = Literal["member", "end_of_access", "retention"]
PROFILE_DELETED: Final = "profile_deleted"
ORGANISATION_DATA_DELETED: Final = "organisation_data_deleted"


class ProfileNotFound(LookupError):
    """No run with this id in the actor's organisation."""


@dataclass(frozen=True)
class Actor:
    """Who deletes: a member, or the system (`user_id` None: end of access, retention)."""

    organisation_id: uuid.UUID
    user_id: uuid.UUID | None = None


# Called inside the transaction of each step, before it commits, with the counts of that step:
# a caller records its progress atomically with the deletion (the request of `app.deletion.job`).
StepHook = Callable[[Session, Counts], None]


def _rowcount(result: object) -> int:
    return int(getattr(result, "rowcount", 0) or 0)


def _delete_identities(db: Session, identity_ids: list[uuid.UUID]) -> Counts:
    """The identity records and the chats that point to them."""
    counts = Counts()
    if not identity_ids:
        return counts
    for data_class in IDENTITY_DATA:
        result = db.execute(
            delete(data_class.model)
            .where(data_class.link.in_(identity_ids))
            .execution_options(synchronize_session=False)
        )
        counts.add(data_class.key, _rowcount(result))
    return counts


def _delete_identity_if_unused(
    db: Session, organisation_id: uuid.UUID, identity_id: uuid.UUID
) -> Counts:
    """The identity record and its chats, when no profile of the organisation uses it any more.

    The record is locked first, so two deletions of the last two profiles of one supplier, or a
    run started on it at the same moment (`POST /runs` locks it too), are serialised."""
    found = db.scalar(
        select(SupplierIdentity.id)
        .where(
            SupplierIdentity.id == identity_id,
            SupplierIdentity.organisation_id == organisation_id,
        )
        .with_for_update()
    )
    if found is None:
        return Counts()
    # A deleted record has no identity link, so any run that names it is a live profile.
    in_use = db.scalar(select(exists().where(ProfileRun.identity_id == identity_id)))
    return Counts() if in_use else _delete_identities(db, [identity_id])


def _delete_profile(db: Session, organisation_id: uuid.UUID, run_id: uuid.UUID) -> Counts:
    """One profile, in the caller's transaction (no commit)."""
    run = db.scalar(
        select(ProfileRun)
        .where(ProfileRun.id == run_id, ProfileRun.organisation_id == organisation_id)
        .with_for_update()
    )
    if run is None:
        raise ProfileNotFound(str(run_id))
    counts = Counts()
    now = utc_now()
    if run.deleted_at is None:
        counts.add(PROFILES, 1)
        run.deleted_at = now
    if run.status not in FINISHED_STATUSES:
        # Queued, running or paused: it ends now. Whether it counts against the quota does not
        # change (a deleted profile still counts; a paused one did not count while it waited).
        run.status = "stopped"
        run.stop_requested = True
        run.finished_at = run.finished_at or now
        clear_fault(run)  # a paused run that is deleted is no longer in error
    identity_id = run.identity_id
    run.identity_id = None
    db.flush()
    for data_class in RUN_CONTENT:
        result = db.execute(
            delete(data_class.model)
            .where(data_class.link == run.id)
            .execution_options(synchronize_session=False)
        )
        counts.add(data_class.key, _rowcount(result))
    if identity_id is not None:
        counts.merge(_delete_identity_if_unused(db, organisation_id, identity_id))
    return counts


def delete_profile(db: Session, run_id: uuid.UUID, actor: Actor) -> Counts:
    """Delete one profile of the actor's organisation and commit. The run stays as a deleted
    record (`deleted_at` set, no identity link): it still counts against the quota and its LLM
    usage rows keep the run id. Its content goes (`RUN_CONTENT`), and its identity record with the
    chats that led to it when no other profile of the organisation uses that record.

    Raises `ProfileNotFound` for a run that is not the organisation's. A run already deleted
    gives zero counts and records nothing. A newly deleted one is recorded in the usage log
    (`profile_deleted`, with the actor and the organisation; never a supplier name)."""
    with span("deletion.profile", {"iscan.run_id": str(run_id)}):
        counts = _delete_profile(db, actor.organisation_id, run_id)
        if counts[PROFILES]:
            db.add(
                UsageEvent(
                    kind=PROFILE_DELETED,
                    user_id=actor.user_id,
                    organisation_id=actor.organisation_id,
                )
            )
        db.commit()
    logger.info("Profile %s deleted: %s", run_id, counts.summary())
    return counts


def _delete_remaining_identity_data(db: Session, organisation_id: uuid.UUID) -> Counts:
    """Every identity record of the organisation that no profile uses, and every identity chat
    that does not lead to a record still in use: unconfirmed chats included.

    The chats are locked first, all of the organisation's: a confirmation in progress holds its
    chat until it has stored its identity record and committed, so this waits for it. The records
    are then selected afresh, by organisation, so the one that confirmation stored is among them
    and is deleted with its chat (QA D2). A confirmation that has not locked its chat yet finds it
    gone (404); a new one is refused while the request is pending (409)."""
    db.execute(
        select(IdentitySession.id)
        .where(IdentitySession.organisation_id == organisation_id)
        .with_for_update()
    ).all()
    unused = ~exists().where(ProfileRun.identity_id == SupplierIdentity.id)
    identity_ids = list(
        db.scalars(
            select(SupplierIdentity.id)
            .where(SupplierIdentity.organisation_id == organisation_id, unused)
            .with_for_update()
        )
    )
    counts = Counts()
    result = db.execute(
        delete(IdentitySession)
        .where(
            IdentitySession.organisation_id == organisation_id,
            or_(
                IdentitySession.identity_id.is_(None),
                IdentitySession.identity_id.in_(identity_ids),
            ),
        )
        .execution_options(synchronize_session=False)
    )
    counts.add("identity_sessions", _rowcount(result))
    if identity_ids:
        result = db.execute(
            delete(SupplierIdentity)
            .where(SupplierIdentity.id.in_(identity_ids))
            .execution_options(synchronize_session=False)
        )
        counts.add("supplier_identities", _rowcount(result))
    return counts


def delete_organisation_data(
    db: Session,
    organisation_id: uuid.UUID,
    actor: Actor,
    origin: DeletionOrigin,
    *,
    on_step: StepHook | None = None,
    beat: Callable[[], None] | None = None,
) -> Counts:
    """Delete every profile of the organisation with the profile deletion, then every identity
    chat and identity record left (unconfirmed chats included); commit after each profile, so
    that a failure keeps what was done and a second call completes the rest. Records
    `organisation_data_deleted` in the usage log with the actor. Kept: the organisation, its
    users, sessions, invitations, acceptances, usage and LLM usage records, and everything global
    (`KEPT_TABLES`).

    `on_step` runs inside each step's transaction with that step's counts; `beat` runs before
    each step (a job extends its lease there)."""
    if actor.organisation_id != organisation_id:
        raise ValueError("the actor belongs to another organisation")
    total = Counts()
    with span("deletion.organisation", {"iscan.deletion_origin": origin}):
        run_ids = list(
            db.scalars(
                select(ProfileRun.id)
                .where(
                    ProfileRun.organisation_id == organisation_id,
                    ProfileRun.deleted_at.is_(None),
                )
                .order_by(ProfileRun.created_at, ProfileRun.id)
            )
        )
        for run_id in run_ids:
            if beat is not None:
                beat()
            step = _delete_profile(db, organisation_id, run_id)
            if on_step is not None:
                on_step(db, step)
            db.commit()
            total.merge(step)
        if beat is not None:
            beat()
        step = _delete_remaining_identity_data(db, organisation_id)
        db.add(
            UsageEvent(
                kind=ORGANISATION_DATA_DELETED,
                user_id=actor.user_id,
                organisation_id=organisation_id,
            )
        )
        if on_step is not None:
            on_step(db, step)
        db.commit()
        total.merge(step)
    logger.info("Organisation %s data deleted (%s): %s", organisation_id, origin, total.summary())
    return total


def preview_counts(db: Session, organisation_id: uuid.UUID) -> Counts:
    """What `delete_organisation_data` would remove now, per data class; nothing is deleted."""
    counts = Counts()
    counts.add(
        PROFILES,
        db.scalar(
            select(func.count())
            .select_from(ProfileRun)
            .where(ProfileRun.organisation_id == organisation_id, ProfileRun.deleted_at.is_(None))
        )
        or 0,
    )
    for data_class in (*RUN_CONTENT, *IDENTITY_DATA):
        counts.add(
            data_class.key,
            db.scalar(
                select(func.count())
                .select_from(data_class.model)
                .where(data_class.model.organisation_id == organisation_id)
            )
            or 0,
        )
    return counts
