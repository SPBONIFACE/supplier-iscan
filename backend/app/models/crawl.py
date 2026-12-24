"""Crawl permissions, the suppression list (spec Data model; #17) and the crawl slots (#96).

`CrawlPermission` is written by the worker, one row per run and domain, and read by the
administrator only: members see the exclusion message of their run, never the record.
`SuppressionEntry` is only a table here: adding and removing entries is administration (#46).
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.ownership import OrganisationOwned

ROBOTS_RESULTS = ("not_checked", "found", "missing", "ai_blocked", "blocked", "unreachable")
CRAWL_DECISIONS = ("allowed", "excluded", "not_crawled", "blocked")
SUPPRESSION_KINDS = ("domain", "person_name")
REDACTION_STATUSES = ("pending", "completed", "failed")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(repr(value) for value in values) + ")"


class CrawlPermission(OrganisationOwned, Base):
    __tablename__ = "crawl_permissions"
    __table_args__ = (
        CheckConstraint(_in("robots_result", ROBOTS_RESULTS), name="robots_result"),
        CheckConstraint(_in("decision", CRAWL_DECISIONS), name="decision"),
        UniqueConstraint("run_id", "domain", name="run_domain"),
    )

    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("profile_runs.id", ondelete="CASCADE"), index=True
    )
    domain: Mapped[str] = mapped_column(String(300))
    robots_result: Mapped[str] = mapped_column(String(20))
    tdm_reservation: Mapped[bool] = mapped_column(Boolean, default=False)
    suppression_hit: Mapped[bool] = mapped_column(Boolean, default=False)
    decision: Mapped[str] = mapped_column(String(20))
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SuppressionEntry(Base):
    """Not organisation-owned: the list is the operator's, and applies to every run."""

    __tablename__ = "suppression_entries"
    __table_args__ = (
        CheckConstraint(_in("kind", SUPPRESSION_KINDS), name="kind"),
        CheckConstraint(
            "redaction_status IS NULL OR " + _in("redaction_status", REDACTION_STATUSES),
            name="redaction_status",
        ),
        Index("ix_suppression_entries_kind_value", "kind", "value"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(20))
    # A domain in lower case, or a person's name (personal data: the table is administrator-only).
    value: Mapped[str] = mapped_column(String(300))
    reason: Mapped[str | None] = mapped_column(String(500))
    requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    added_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    removed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    removal_reason: Mapped[str | None] = mapped_column(String(500))
    # The job that applies the entry to existing profiles (#46): `pending`, `completed` or
    # `failed`, and once completed the number of profiles it changed. Null for an entry made
    # before the job existed.
    redaction_status: Mapped[str | None] = mapped_column(String(20))
    redaction_profiles_affected: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CrawlSlot(Base):
    """The rate limit of one domain, shared by all workers (`app.collection.limiter`, #96). Working
    state, not a record: it names no domain, supplier, run or organisation."""

    __tablename__ = "crawl_slots"

    domain_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    holder: Mapped[uuid.UUID | None]  # the request in flight; null when there is none
    lease_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    next_request_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
