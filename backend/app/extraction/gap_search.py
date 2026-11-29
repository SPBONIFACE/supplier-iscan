"""The targeted search for empty fields (spec F3, #191).

Once the extraction has examined every section, the fields declared `gap_search` in the profile
definition that still read `not_found` are looked for once more: ONE retrieval request names them
(English label and extraction hint), at most `COLLECT_GAP_SEARCH_URLS` new addresses are read
under every collection rule, and only those fields are extracted, only from those new sources,
under every extraction rule. A value kept turns the field's `not_found` fact into a `proposed`
one; nothing else changes.

Boundaries that hold here:
- Code decides when the search runs, what is read and what is kept; the model is never asked to.
- The retrieval query passes the full redaction gate (`make_retriever`), the extraction request
  the redaction of `ask`, and every new source is redacted before it is stored (`store_source`).
- The run records the search (`ProfileRun.gap_search_at`) before the request is sent, so a resumed
  or re-executed extraction stage never sends it twice.
- Budget exhausted, a retrieval or structuring provider failure, or no usable address end the
  search; the facts stay as they are and the run goes on to the assessment. A stop request
  (`RunStopped`) and an unavailable redaction (`RedactionUnavailable`) propagate as everywhere.
- One log line: counts and an outcome only, never a name, an address or a quote. The run stages,
  the progress display and the failure log are unchanged.
"""

import logging
import uuid
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from functools import partial

from sqlalchemy import select

from app.collection.budget import RequestBudget
from app.collection.collector import Collector, same_text_key
from app.collection.failures import RetrievalFailed
from app.collection.retrieval import IdentityRecord, gap_fields_text, make_retriever
from app.collection.settings import CollectionSettings, load_collection_settings
from app.collection.source_store import SourceRecord, identity_redaction, store_source
from app.crawl import DatabaseSuppressionList, PermittedFetcher, build_client, record_permission
from app.db import utc_now
from app.extraction.settings import ExtractionSettings, load_extraction_settings
from app.extraction.stage import (
    WEBSITE_FIELD,
    Kept,
    Tally,
    _ask_safely,
    _client,
    _load,
    chunks,
    judge,
)
from app.http_client import GuardedClient
from app.limits.budget import RunBudgetExhausted, spent
from app.models import CrawlPermission, Fact, ProfileRun, Source, SupplierIdentity
from app.profile_definition import FieldDefinition, ProfileDefinition
from app.prompts import PromptSet
from app.redaction import RedactionUnavailable, gate_for
from app.runs.stages import DependencyUnavailable, StageContext

logger = logging.getLogger(__name__)

# The outbound requests of the search, permission checks and redirect hops included.
MAX_REQUESTS = 20
# Domains the run recorded as refusing it: named to the provider as excluded, never requested.
REFUSING_DECISIONS = ("excluded", "blocked")
BUDGET_MESSAGE = "The run reached its cost budget, so the targeted search was not made."

GapSearch = Callable[[StageContext], None]


def make_gap_search(
    definition: ProfileDefinition,
    prompts: PromptSet,
    run_budget_eur: Decimal | None,
    contact_url: str | None,
    collection: CollectionSettings | None = None,
    extraction: ExtractionSettings | None = None,
    *,
    client_factory: Callable[..., GuardedClient] | None = None,
) -> GapSearch:
    """The search, run by the extraction stage once every section was examined.
    `client_factory` is for tests (a client over a mock transport)."""
    limits = collection or load_collection_settings()
    extract_limits = extraction or load_extraction_settings()
    flagged = [
        item
        for item in definition.fields()
        if item.kind == "fact" and item.gap_search and item.id != WEBSITE_FIELD
    ]

    def search(context: StageContext) -> None:
        if not flagged:
            return
        empty, skip = _plan(context, flagged, limits, run_budget_eur)
        if skip is not None:
            logger.info("Targeted search for run %s not made: %s", context.run_id, skip)
            return
        if not _record(context):
            return  # made by an earlier execution of the stage: never sent twice
        not_sent: list[bool] = []
        try:
            read, stored, outcome = _collect(
                context, empty, prompts, limits, contact_url, client_factory, not_sent
            )
        except RedactionUnavailable:
            if not_sent:
                _unrecord(context)  # the query was never sent: the resumed stage may send it
            raise
        found = 0
        if outcome == "completed" and not stored:
            outcome = "no_usable_address"
        elif stored:
            found, outcome = _extract(context, empty, stored, prompts, extract_limits, outcome)
        logger.info(
            "Targeted search for run %s: %d fields searched, %d addresses read, %d facts found, "
            "outcome=%s",
            context.run_id,
            len(empty),
            read,
            found,
            outcome,
        )

    return search


def _plan(
    context: StageContext,
    flagged: list[FieldDefinition],
    limits: CollectionSettings,
    run_budget_eur: Decimal | None,
) -> tuple[list[FieldDefinition], str | None]:
    """The empty `gap_search` fields, and the reason the search is not made (None: it is)."""
    with context.database.session() as db:
        run = db.get(ProfileRun, context.run_id)
        if run is None or run.gap_search_at is not None:
            return [], "already made"
        empty_ids = set(
            db.scalars(
                select(Fact.field).where(
                    Fact.run_id == context.run_id,
                    Fact.status == "not_found",
                    Fact.field.in_([item.id for item in flagged]),
                )
            )
        )
        identity = db.scalar(select(SupplierIdentity).where(SupplierIdentity.id == run.identity_id))
        empty = [item for item in flagged if item.id in empty_ids]
        if not empty:
            return [], "no empty field"
        if context.providers is None:
            return empty, "no providers"
        if identity is None or (identity.natural_person and not identity.website):
            # As for retrieval (owner decision, 3 Nov 2026): the query would identify nobody.
            return empty, "natural person without a website"
        if limits.gap_search_urls <= 0:
            return empty, "disabled"
        if run_budget_eur is not None and (
            spent(db, context.organisation_id, context.run_id)
            > run_budget_eur - limits.gap_search_reserve_eur
        ):
            return empty, "budget reserve"
        return empty, None


def _record(context: StageContext) -> bool:
    """Record the search on the run before anything is sent; False when it was already made."""
    with context.database.session() as db:
        run = db.scalar(select(ProfileRun).where(ProfileRun.id == context.run_id).with_for_update())
        if run is None or run.gap_search_at is not None:
            return False
        run.gap_search_at = utc_now()
        db.commit()
        return True


def _unrecord(context: StageContext) -> None:
    with context.database.session() as db:
        run = db.get(ProfileRun, context.run_id)
        if run is not None:
            run.gap_search_at = None
            db.commit()


def _collect(
    context: StageContext,
    empty: list[FieldDefinition],
    prompts: PromptSet,
    limits: CollectionSettings,
    contact_url: str | None,
    client_factory: Callable[..., GuardedClient] | None,
    not_sent: list[bool],
) -> tuple[int, set[uuid.UUID], str]:
    """The one retrieval request and the addresses read: the number read, the ids of the sources
    stored, and the outcome so far. `not_sent` gets an entry when the redaction of the query
    failed, so that the request was never sent."""
    database = context.database
    with database.session() as db:
        identity = db.scalar(
            select(SupplierIdentity)
            .join(ProfileRun, ProfileRun.identity_id == SupplierIdentity.id)
            .where(ProfileRun.id == context.run_id)
        )
        if identity is None:  # checked by `_plan`
            return 0, set(), "no_usable_address"
        record = IdentityRecord(
            identity.legal_name,
            identity.website,
            identity.country,
            identity.group_name,
            identity.group_website,
        )
        redaction = identity_redaction(db, context.run_id)
        rows = list(
            db.execute(
                select(Source.id, Source.url, Source.redacted_text).where(
                    Source.run_id == context.run_id
                )
            )
        )
        permissions = list(
            db.execute(
                select(CrawlPermission.domain, CrawlPermission.decision).where(
                    CrawlPermission.run_id == context.run_id
                )
            )
        )
    before = {row.id for row in rows}
    stored_keys = {same_text_key(row.redacted_text) for row in rows}
    contacted = {domain.lower().removeprefix("www.") for domain, _decision in permissions}
    refusing = [domain for domain, decision in permissions if decision in REFUSING_DECISIONS]

    outcome = "completed"
    if context.providers is None:  # checked by `_plan`
        return 0, set(), "no_usable_address"
    search = make_retriever(
        context.providers,
        prompts,
        gate_for(database),
        redaction,
        record,
        context.call_context,
        (),  # one request, without focus
        low_value_hosts=limits.low_value_hosts,
        check_stop=context.check_stop,
        gap_fields=gap_fields_text([(item.labels["en"], item.extraction_hint) for item in empty]),
    )

    def retrieve(lacking: list[str], excluded: tuple[str, ...]) -> list[str]:
        nonlocal outcome
        try:
            return search(lacking, excluded)
        except RunBudgetExhausted:
            outcome = "budget_exhausted"  # the call was not made (#30)
            raise RetrievalFailed("attempt_cap", BUDGET_MESSAGE) from None
        except RetrievalFailed:
            outcome = "retrieval_failed"
            raise
        except RedactionUnavailable:
            not_sent.append(True)  # the query is redacted before the call: nothing was sent
            raise

    # The run's domains count against `COLLECT_MAX_DOMAINS`; at most MAX_REQUESTS requests.
    budget = RequestBudget(min(MAX_REQUESTS, limits.max_requests), limits.max_domains)
    budget.domains |= contacted
    settings = replace(limits, max_retrieval_urls=limits.gap_search_urls, max_linked_pdfs=0)
    client = (
        client_factory(before_request=budget)
        if client_factory
        else build_client(contact_url, before_request=budget)
    )
    with client:
        fetcher = PermittedFetcher(
            client,
            DatabaseSuppressionList(database),
            partial(record_permission, database, context.run_id, context.organisation_id),
            never_contact=settings.never_contact_hosts,
        )

        def store(source: SourceRecord) -> bool:
            stored_id = store_source(
                database,
                context.run_id,
                context.organisation_id,
                source,
                skip_redacted=lambda text: same_text_key(text) in stored_keys,
            )
            return stored_id is not None

        collector = Collector(
            fetcher,
            settings,
            store,
            check_stop=context.check_stop,
            known_texts=[row.redacted_text for row in rows],
            known_urls=[row.url for row in rows],
            closed_domains=refusing,
        )
        read = collector.search_gaps(retrieve)
    with database.session() as db:
        after = set(db.scalars(select(Source.id).where(Source.run_id == context.run_id)))
    return read, after - before, outcome


def _extract(
    context: StageContext,
    empty: list[FieldDefinition],
    new_ids: set[uuid.UUID],
    prompts: PromptSet,
    limits: ExtractionSettings,
    outcome: str,
) -> tuple[int, str]:
    """Only the empty fields, only from the new sources, under every rule of `judge`. Returns
    the number of facts found and the outcome."""
    database = context.database
    sources, redaction, supplier = _load(database, context.run_id)
    new = [source for source in sources if source.id in new_ids]
    kept: dict[str, Kept] = {}
    tally = Tally()
    pending = list(empty)
    try:
        client = _client(context.providers)
        gate = gate_for(database)
        for source in new:
            for chunk in chunks(source.text, limits.max_input_chars):
                if not pending:
                    break
                wanted = {item.id: item for item in pending}
                answered, dropped = _ask_safely(
                    context, client, gate, redaction, prompts, source, chunk, pending, supplier
                )
                tally.invalid_items += dropped
                for item in answered:
                    if item.status != "found" or item.field in kept:
                        continue
                    result = judge(item, source, tally, wanted, limits, supplier)
                    if result is not None:
                        kept[item.field] = result
                pending = [item for item in pending if item.id not in kept]
    except RunBudgetExhausted:
        outcome = "budget_exhausted"
    except DependencyUnavailable:
        outcome = "structuring_failed"
    return _fill(context, kept, tally), outcome


def _fill(context: StageContext, kept: dict[str, Kept], tally: Tally) -> int:
    """One transaction: each kept value replaces its field's `not_found` fact (never a fact found
    before, never a second fact), and the counts are added to the run."""
    filled = 0
    with context.database.session() as db:
        run = db.scalar(select(ProfileRun).where(ProfileRun.id == context.run_id).with_for_update())
        if run is None:
            return 0
        for field, result in kept.items():
            fact = db.scalar(
                select(Fact).where(
                    Fact.run_id == context.run_id,
                    Fact.field == field,
                    Fact.status == "not_found",
                )
            )
            if fact is None:
                continue
            fact.status = "proposed"
            fact.value, fact.quote = result.value, result.quote
            fact.quote_redacted = result.quote_redacted
            fact.source_id, fact.source_url = result.source.id, result.source.url
            fact.source_type = result.source.source_type
            fact.group_level = result.group_level
            fact.publisher = result.source.publisher[:300]
            fact.author = result.source.author
            fact.fetched_at = result.source.fetched_at
            filled += 1
        run.grounding_failures += tally.grounding_failures
        run.invalid_items += tally.invalid_items
        db.commit()
    return filled
