"""Applying suppression entries to what is already stored (#46; spec Data protection).

The job (`SUPPRESSION_JOB`, on the #13 queue) applies one entry to the stored profiles of every
organisation, to the demo profiles and, for a person's name, to identity-chat transcripts (owner
input 11). At the end of every run, `recheck_run` applies the active entries to that run, so a
source stored while the job was running is covered too. Both are idempotent: what is already
removed or redacted is not changed again, and the count of affected profiles is then 0.

- A `domain` entry: the stored text of every source on the domain or a subdomain is deleted; a
  fact citing such a source loses its value and its quote; the run records the domain as
  excluded (`CrawlPermission`, `suppression_hit`), so the card, the PDF and the comparison show
  "source excluded at the site owner's request" (owner decision on question 1, option b). An
  assessment statement citing such a fact is kept (owner input 9).
- A `person_name` entry: every whole-word occurrence, matched by the redaction engine's forced-name
  matching (`forced_name_spans`), becomes `[…]` in source text and author, fact values, quotes and
  author, statement text and transcripts. A changed quote is flagged `quote_redacted` and still
  passes the grounding check against the updated source text. Member notes and buyer inputs are
  not extracts and are not touched.

A removal never runs anything: nothing is restored. Entry values never reach logs or telemetry.
"""

import copy
import logging
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app import queue
from app.crawl.permissions import EXCLUSION_MESSAGE, domain_of
from app.db import Database, utc_now
from app.extraction.grounding import normalise, quote_in_text
from app.models import (
    AssessmentItem,
    CrawlPermission,
    DemoProfile,
    Fact,
    IdentitySession,
    ProfileRun,
    Source,
    SuppressionEntry,
)
from app.redaction.engine import Span, apply_omissions, forced_name_spans
from app.runs.stages import LeaseLost
from app.suppression.domains import ascii_domain
from app.telemetry import TRACEPARENT, context_from_traceparent, span

logger = logging.getLogger(__name__)

SUPPRESSION_JOB: Final = "suppression_entry"  # the kind of the queue job; payload {"entry_id"}
# A failed attempt is retried until this many attempts were made; then the job is `failed`.
MAX_ATTEMPTS: Final = 3


@dataclass
class Changes:
    """What was changed: profiles are runs and demo profiles."""

    runs: set[uuid.UUID] = field(default_factory=set)
    demo_profiles: set[uuid.UUID] = field(default_factory=set)

    @property
    def profiles(self) -> int:
        return len(self.runs) + len(self.demo_profiles)


def _matching_domain(url: str | None, domains: Sequence[str]) -> str | None:
    """The entry domain that covers the URL's host (the domain itself or a subdomain)."""
    if not url:
        return None
    try:
        host = ascii_domain(domain_of(url))
    except ValueError:
        return None
    for domain in domains:
        if host == domain or host.endswith("." + domain):
            return domain
    return None


class _Names:
    """The person names of the entries, applied with the engine's forced-name matching."""

    def __init__(self, names: Sequence[str]) -> None:
        self.names = tuple(names)

    def spans(self, text: str) -> list[Span]:
        return forced_name_spans(text, self.names)

    def redact(self, text: str | None) -> str | None:
        if not text:
            return text
        spans = self.spans(text)
        return apply_omissions(text, spans) if spans else text

    def redact_quote(self, quote: str, old_text: str | None, new_text: str | None) -> str:
        """The quote with the names redacted, still found in the updated source text.

        Redacting the quote on its own gives the same result unless an occurrence crosses its
        edge; then the quote is cut from the updated text at the same place, widened over that
        occurrence, so that it stays a verbatim extract of it."""
        direct = self.redact(quote) or quote
        if old_text is None or new_text is None or quote_in_text(direct, normalise(new_text)):
            return direct
        start = old_text.find(quote)
        if start < 0:
            return direct
        end = start + len(quote)
        spans = self.spans(old_text)
        for low, high in spans:
            if low < start < high:
                start = low
            if low < end < high:
                end = high
        inner = [(low - start, high - start) for low, high in spans if start <= low and high <= end]
        return apply_omissions(old_text[start:end], inner)


def _lock_runs(db: Session, run_ids: set[uuid.UUID] | None) -> set[uuid.UUID]:
    """The runs to apply the entries to (the given ones, or every run), locked `FOR SHARE` in id
    order before any of their sources, facts or statements is read for change, and without the
    deleted ones (#43). Every writer of a run's content takes the run row first, as a profile
    deletion does (`FOR UPDATE`): so a deletion and this job wait for each other instead of
    deadlocking, and the job never writes for a deleted run (QA D1)."""
    query = (
        select(ProfileRun.id)
        .where(ProfileRun.deleted_at.is_(None))
        .order_by(ProfileRun.id)
        .with_for_update(read=True)
    )
    if run_ids is not None:
        query = query.where(ProfileRun.id.in_(run_ids))
    return set(db.scalars(query))


def _runs_filter(statement: Any, column: Any, run_ids: set[uuid.UUID] | None) -> Any:
    return statement if run_ids is None else statement.where(column.in_(run_ids))


def _apply_domains(
    db: Session, domains: Sequence[str], run_ids: set[uuid.UUID] | None, changes: Changes
) -> None:
    hits: dict[tuple[uuid.UUID, uuid.UUID], set[str]] = {}
    emptied: list[uuid.UUID] = []
    matched_sources: set[uuid.UUID] = set()
    rows = db.execute(
        _runs_filter(
            select(
                Source.id,
                Source.url,
                Source.run_id,
                Source.organisation_id,
                Source.redacted_text != "",
            ),
            Source.run_id,
            run_ids,
        )
    ).all()
    for source_id, url, run_id, organisation_id, has_text in rows:
        domain = _matching_domain(url, domains)
        if domain is None:
            continue
        matched_sources.add(source_id)
        hits.setdefault((run_id, organisation_id), set()).add(domain)
        if has_text:
            emptied.append(source_id)
            changes.runs.add(run_id)
    if emptied:
        db.execute(update(Source).where(Source.id.in_(emptied)).values(redacted_text=""))

    facts = db.scalars(
        _runs_filter(
            select(Fact).where(Fact.source_url.is_not(None) | Fact.source_id.is_not(None)),
            Fact.run_id,
            run_ids,
        )
    )
    for fact in facts:
        domain = _matching_domain(fact.source_url, domains)
        if domain is None and fact.source_id in matched_sources:
            domain = next(iter(hits.get((fact.run_id, fact.organisation_id), set())), None)
        if domain is None:
            continue
        hits.setdefault((fact.run_id, fact.organisation_id), set()).add(domain)
        if fact.value is not None or fact.quote is not None or fact.original_value is not None:
            fact.value = fact.quote = fact.original_value = None
            fact.quote_redacted = False
            changes.runs.add(fact.run_id)

    now = utc_now()
    for (run_id, organisation_id), found in hits.items():
        if _record_exclusion(db, run_id, organisation_id, found, now):
            changes.runs.add(run_id)


def _record_exclusion(
    db: Session, run_id: uuid.UUID, organisation_id: uuid.UUID, domains: set[str], now: datetime
) -> bool:
    """The run records each domain as excluded at the site owner's request. True on a change."""
    changed = False
    existing = {
        row.domain: row
        for row in db.scalars(select(CrawlPermission).where(CrawlPermission.run_id == run_id))
    }
    for row in existing.values():
        if _matching_domain(f"https://{row.domain}/", list(domains)) and (
            row.decision != "excluded" or not row.suppression_hit
        ):
            row.decision, row.suppression_hit = "excluded", True
            changed = True
    for domain in sorted(domains - set(existing)):
        db.add(
            CrawlPermission(
                run_id=run_id,
                organisation_id=organisation_id,
                domain=domain,
                robots_result="not_checked",
                tdm_reservation=False,
                suppression_hit=True,
                decision="excluded",
                checked_at=now,
            )
        )
        changed = True
    return changed


def _apply_names(
    db: Session, names: _Names, run_ids: set[uuid.UUID] | None, changes: Changes
) -> None:
    texts: dict[uuid.UUID, tuple[str, str]] = {}  # source id -> (text before, text after)
    for source in db.scalars(_runs_filter(select(Source), Source.run_id, run_ids)):
        before = source.redacted_text
        after = names.redact(before) or before
        author = names.redact(source.author)
        if after != before:
            source.redacted_text = after
            texts[source.id] = (before, after)
        if after != before or author != source.author:
            source.author = author
            changes.runs.add(source.run_id)

    for fact in db.scalars(_runs_filter(select(Fact), Fact.run_id, run_ids)):
        changed = False
        for column in ("value", "original_value", "author"):
            current = getattr(fact, column)
            redacted = names.redact(current)
            if redacted != current:
                setattr(fact, column, redacted)
                changed = True
        if fact.quote:
            if fact.source_id in texts:
                old_text, new_text = texts[fact.source_id]
                quote = names.redact_quote(fact.quote, old_text, new_text)
            else:
                quote = names.redact(fact.quote) or fact.quote
            if quote != fact.quote:
                fact.quote, fact.quote_redacted = quote, True
                changed = True
        if changed:
            changes.runs.add(fact.run_id)

    for item in db.scalars(_runs_filter(select(AssessmentItem), AssessmentItem.run_id, run_ids)):
        changed = False
        for column in ("text", "original_text", "gap_evidence"):
            current = getattr(item, column)
            redacted = names.redact(current)
            if redacted != current:
                setattr(item, column, redacted)
                changed = True
        if changed:
            changes.runs.add(item.run_id)


def _apply_transcripts(db: Session, names: _Names) -> None:
    """Identity-chat transcripts (owner input 11). They are not profiles: not counted."""
    for session in db.scalars(select(IdentitySession)):
        turns = copy.deepcopy(session.transcript or [])
        changed = False
        for turn in turns:
            text = turn.get("text") if isinstance(turn, dict) else None
            if isinstance(text, str):
                redacted = names.redact(text)
                if redacted != text:
                    turn["text"] = redacted
                    changed = True
        if changed:
            session.transcript = turns


def _apply_demo(
    db: Session, domains: Sequence[str], names: _Names | None, changes: Changes
) -> None:
    """The demo profiles hold copies of facts and statements (no source text)."""
    for profile in db.scalars(select(DemoProfile)):
        facts = copy.deepcopy(profile.facts or [])
        assessment = copy.deepcopy(profile.assessment or {})
        run = copy.deepcopy(profile.run or {})
        excluded = {item.get("domain") for item in run.get("excluded_sources", [])}
        for fact in facts:
            domain = _matching_domain(fact.get("source_url"), domains)
            if domain is not None:
                if domain not in excluded:
                    run.setdefault("excluded_sources", []).append(
                        {"domain": domain, "message": EXCLUSION_MESSAGE}
                    )
                    excluded.add(domain)
                fact.update(value=None, quote=None, original_value=None, quote_redacted=False)
            elif names is not None:
                for key in ("value", "original_value", "author"):
                    if isinstance(fact.get(key), str):
                        fact[key] = names.redact(fact[key])
                if isinstance(fact.get("quote"), str):
                    quote = names.redact(fact["quote"])
                    if quote != fact["quote"]:
                        fact.update(quote=quote, quote_redacted=True)
        if names is not None:
            for item in assessment.get("items", []):
                for key in ("text", "original_text", "gap_evidence"):
                    if isinstance(item.get(key), str):
                        item[key] = names.redact(item[key])
        if facts != profile.facts or assessment != profile.assessment or run != profile.run:
            profile.facts, profile.assessment, profile.run = facts, assessment, run
            changes.demo_profiles.add(profile.id)


def apply_entries(
    db: Session, entries: Iterable[SuppressionEntry], run_ids: set[uuid.UUID] | None = None
) -> Changes:
    """Apply the entries to the given runs, or to everything stored (`None`: every organisation,
    the demo profiles and the identity transcripts). The caller commits."""
    entries = list(entries)
    domains = [entry.value for entry in entries if entry.kind == "domain"]
    person_names = [entry.value for entry in entries if entry.kind == "person_name"]
    names = _Names(person_names) if person_names else None
    changes = Changes()
    live = _lock_runs(db, run_ids) if domains or names is not None else set()
    if domains:
        _apply_domains(db, domains, live, changes)
    if names is not None:
        _apply_names(db, names, live, changes)
    if run_ids is None:
        if names is not None:
            _apply_transcripts(db, names)
        if domains or names is not None:
            _apply_demo(db, domains, names, changes)
    return changes


def apply_entry(database: Database, entry_id: uuid.UUID, beat: Callable[[], None]) -> int:
    """The job's work: apply one entry everywhere and record `completed` with the count, in one
    transaction (a failure leaves nothing half-applied)."""
    with database.session() as db:
        entry = db.get(SuppressionEntry, entry_id)
        if entry is None:
            return 0
        beat()
        changes = apply_entries(db, [entry])
        beat()
        affected = changes.profiles
        if entry.redaction_status == "completed" and entry.redaction_profiles_affected:
            # A second run of the same job (its lease expired and another worker claimed it)
            # finds the work done: it adds to the count, never resets it to 0.
            affected += entry.redaction_profiles_affected
        entry.redaction_status = "completed"
        entry.redaction_profiles_affected = affected
        db.commit()
        return affected


def _mark_failed(database: Database, entry_id: uuid.UUID) -> None:
    with database.session() as db:
        entry = db.get(SuppressionEntry, entry_id)
        if entry is not None:
            entry.redaction_status = "failed"
            entry.redaction_profiles_affected = None
            db.commit()


def process_job(
    database: Database,
    worker_id: str,
    lease: Any,
    now: Callable[[], datetime],
    job: queue.ClaimedJob,
) -> bool:
    """Run one claimed suppression job. A failed attempt is retried until `MAX_ATTEMPTS`; then
    the entry's job is `failed`. Logs name the entry id and the error type, never the value."""
    entry_id = uuid.UUID(str(job.payload["entry_id"]))

    def beat() -> None:
        with database.session() as db:
            if not queue.heartbeat(db, job.id, worker_id, lease, now()):
                raise LeaseLost

    with span(
        "job.process",
        {"iscan.job_kind": job.kind, "iscan.job_attempt": job.attempts},
        parent=context_from_traceparent(job.payload.get(TRACEPARENT)),
    ):
        try:
            if job.attempts > MAX_ATTEMPTS:
                raise RuntimeError("claimed too many times")
            affected = apply_entry(database, entry_id, beat)
        except LeaseLost:
            logger.warning("Suppression entry %s: lease lost to another worker", entry_id)
            return True
        except Exception as error:  # noqa: BLE001 - every failure is retried, then recorded
            logger.warning(
                "Suppression entry %s: attempt %s failed (%s)",
                entry_id,
                job.attempts,
                type(error).__name__,
            )
            if job.attempts < MAX_ATTEMPTS:
                with database.session() as db:
                    queue.retry(db, job.id, worker_id)
                return True
            _mark_failed(database, entry_id)
            logger.error(
                "Suppression entry %s: job failed after %s attempts", entry_id, job.attempts
            )
            with database.session() as db:
                queue.finish(db, job.id, worker_id, now(), ok=False)
            return True
        logger.info("Suppression entry %s applied: %s profiles affected", entry_id, affected)
        with database.session() as db:
            queue.finish(db, job.id, worker_id, now())
        return True


def recheck_run(database: Database, run_id: uuid.UUID) -> None:
    """At the end of a run: apply the active entries to it, so that a source it stored while an
    entry's job was running is covered. A failure is logged and does not change the run."""
    try:
        with database.session() as db:
            entries = list(
                db.scalars(select(SuppressionEntry).where(SuppressionEntry.removed_at.is_(None)))
            )
            if not entries:
                return
            changes = apply_entries(db, entries, {run_id})
            db.commit()
        if changes.profiles:
            logger.info("Run %s: suppression re-check changed the run", run_id)
    except Exception as error:  # noqa: BLE001 - logged; the run's own outcome stands
        logger.error("Run %s: suppression re-check failed (%s)", run_id, type(error).__name__)
