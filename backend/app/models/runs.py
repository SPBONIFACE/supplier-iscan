"""Supplier identities, profile runs and the job queue (spec Data model; #13).

`SupplierIdentity` is created and confirmed by #16; #13 only reads it. `ProfileRun` is the record
the member follows. `Job` is the generic PostgreSQL job queue (`app.queue`): one row per unit of
work, claimed with `FOR UPDATE SKIP LOCKED` and held under a lease that expires.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.ownership import OrganisationOwned

RUN_STATUSES = (
    "queued",
    "running",
    "paused",
    "stopped",
    "failed",
    "insufficient_sources",
    "partial",
    "completed",
)
# A run in one of these states never changes again.
FINISHED_STATUSES = ("stopped", "failed", "insufficient_sources", "partial", "completed")
RUN_STAGES = ("identity", "collection", "extraction", "assessment")
RUN_DEPENDENCIES = (
    "structuring_provider",
    "retrieval_provider",
    "llm_provider",
    "registry",
    "website",
    "database",
    "network",
)
JOB_STATES = ("queued", "running", "done", "failed")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(repr(value) for value in values) + ")"


class SupplierIdentity(OrganisationOwned, Base):
    __tablename__ = "supplier_identities"

    legal_name: Mapped[str] = mapped_column(String(300))
    website: Mapped[str | None] = mapped_column(String(2000))
    country: Mapped[str | None] = mapped_column(String(100))
    sector: Mapped[str | None] = mapped_column(String(200))
    registry_ids: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    natural_person: Mapped[bool] = mapped_column(Boolean, default=False)
    # The registry address of a natural person (sole trader), for redaction only: personal data,
    # never exposed and never logged. Always None for a company.
    registered_address: Mapped[str | None] = mapped_column(String(500))
    # The parent group found by the identity check (#195): another entity, public registry data.
    group_name: Mapped[str | None] = mapped_column(String(300))
    group_website: Mapped[str | None] = mapped_column(String(2000))
    confirmed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    # An identity is confirmed once it has a confirmation time (#16 sets both fields).
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ProfileRun(OrganisationOwned, Base):
    __tablename__ = "profile_runs"
    __table_args__ = (
        CheckConstraint(_in("status", RUN_STATUSES), name="status"),
        CheckConstraint(_in("stage", RUN_STAGES), name="stage"),
        CheckConstraint("profile_language IN ('en', 'fr')", name="profile_language"),
        CheckConstraint(
            "pause_dependency IS NULL OR " + _in("pause_dependency", RUN_DEPENDENCIES),
            name="pause_dependency",
        ),
        Index("ix_profile_runs_organisation_id_created_at", "organisation_id", "created_at"),
    )

    # Null once the profile is deleted (#43): the deleted record keeps no link to the supplier.
    identity_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("supplier_identities.id"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    # The language of the card and its PDF, copied from the identity chat when the run starts: the
    # chat has a shorter retention than the profile.
    profile_language: Mapped[str] = mapped_column(String(2), default="en", server_default="en")
    status: Mapped[str] = mapped_column(String(30), default="queued")
    # The stage being executed (or to execute next); earlier stages are complete.
    stage: Mapped[str] = mapped_column(String(20), default="identity")
    stop_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    counts_against_quota: Mapped[bool] = mapped_column(Boolean, default=True)
    pause_dependency: Mapped[str | None] = mapped_column(String(30))
    pause_reason: Mapped[str | None] = mapped_column(String(300))
    error: Mapped[str | None] = mapped_column(String(300))
    # Why and when the run is paused or failed (#48, `app.runs.error_codes`): codes and
    # configuration ids only, never exception text. Null otherwise.
    error_code: Mapped[str | None] = mapped_column(String(40))
    error_provider: Mapped[str | None] = mapped_column(String(40))
    error_config_id: Mapped[str | None] = mapped_column(String(200))
    errored_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The provider configurations in effect when the run was started (#48), used until it is
    # finished; drafting on a finished run uses the choice then in effect. Null (older runs, or a
    # rolled-back API): the configuration default.
    retrieval_config_id: Mapped[str | None] = mapped_column(String(100))
    structuring_config_id: Mapped[str | None] = mapped_column(String(100))
    # The retrieval one was chosen by an administrator: the run pauses if it cannot be used.
    retrieval_config_chosen: Mapped[bool | None] = mapped_column(Boolean)
    # Set by the collection stage (#18): the confirmed name is on none of the website's sources.
    identity_to_verify: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # Set by the extraction stage (#23): values discarded by the grounding check, and items that
    # did not match the schema after one retry.
    grounding_failures: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    invalid_items: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Set by the assessment stage (#25): items rejected by the validation rules, and the time the
    # draft was stored (null until then: a resumed stage does not draft twice). Items that did not
    # match the schema are counted in `invalid_items`.
    rejected_statements: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    assessment_drafted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set by the extraction stage (#191): when the targeted search for empty fields was made
    # (null when it was not). A resumed or re-executed stage never sends it twice. Not exposed.
    gap_search_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set when the run ends `partial` at its cost budget (#30): the ids of the sections not
    # covered (a section only partly extracted included; `recommendations` stands for the
    # recommendations) and the plain explanation. Empty and null for every other status.
    uncovered_sections: Mapped[list[Any]] = mapped_column(JSON, default=list)
    partial_explanation: Mapped[str | None] = mapped_column(Text)
    # Set by the stages that load the profile definition and the prompt set (#21, #26).
    profile_definition_hash: Mapped[str | None] = mapped_column(String(100))
    prompt_set_hash: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set when the profile is deleted (#43, `app.deletion`): the row stays, with no supplier
    # content and no identity link, so that it still counts against the quota and its LLM usage
    # rows keep the run id. Member endpoints never see a deleted run (`OrganisationScope`), and
    # the database refuses any new row for it (trigger of the #43 migration).
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Job(Base):
    """One unit of background work. Not organisation-owned: the payload only names ids."""

    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint(_in("state", JOB_STATES), name="state"),
        Index("ix_jobs_state_lease_expires_at", "state", "lease_expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    state: Mapped[str] = mapped_column(String(10), default="queued")
    locked_by: Mapped[str | None] = mapped_column(String(100))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
