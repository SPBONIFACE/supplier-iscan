"""The collection stage of a run (spec Flow 1 step 4, F2).

Since #103 the stage is `DEFAULT_STAGES["collection"]` (`app.runs.stages.collection_stage`).
GUARD (#19): `make_collection_stage` raises `RedactionNotWired` unless
`source_store.REDACTION_WIRED` is True, that is unless the single source-storage function
redacts. Tests pass `allow_unredacted=True` with synthetic fixture sites and mock transports.

Every outbound request of the run (permission checks included) passes a `RequestBudget` (#103) and
holds the slot of its domain, shared by all workers (#96).
"""

import logging
from collections.abc import Callable
from functools import partial

from sqlalchemy import delete, select

from app.collection import source_store
from app.collection.budget import RequestBudget
from app.collection.collector import Collector, RetrieveFn
from app.collection.failures import RetrievalFailed
from app.collection.french_source import store_french_source
from app.collection.gleif_source import store_gleif_source
from app.collection.limiter import DomainRateLimiter
from app.collection.retrieval import IdentityRecord, make_retriever
from app.collection.settings import CollectionSettings, load_collection_settings
from app.collection.source_store import SourceRecord, identity_redaction, store_source
from app.crawl import DatabaseSuppressionList, PermittedFetcher, build_client, record_permission
from app.http_client import GuardedClient
from app.limits.budget import RunBudgetExhausted
from app.models import ProfileRun, RunFailure, SupplierIdentity
from app.prompts import PromptSet, load_prompt_set
from app.providers import ProviderError
from app.redaction import gate_for
from app.registries.http import Fetch
from app.runs.stages import DependencyUnavailable, Stage, StageContext, StageOutcome

logger = logging.getLogger(__name__)


BUDGET_MESSAGE = "The run reached its cost budget, so the search for further sources was not made."


class RedactionNotWired(RuntimeError):
    """Collection was asked to run before #19 made source storage redact."""


def ensure_collection_allowed(allow_unredacted: bool = False) -> None:
    if not source_store.REDACTION_WIRED and not allow_unredacted:
        raise RedactionNotWired(
            "Collection is disabled until redaction before storage (#19) is merged."
        )


def make_collection_stage(
    contact_url: str | None,
    settings: CollectionSettings | None = None,
    *,
    allow_unredacted: bool = False,
    client_factory: Callable[..., GuardedClient] | None = None,
    prompt_set: PromptSet | None = None,
    register_fetch: Fetch | None = None,
) -> Stage:
    """The `collection` stage. `client_factory` is for tests (a client over a mock transport).

    The ladder is the website, its sitemaps, then the retrieval provider (when the run has
    providers). The stage ends the run `insufficient_sources` when no source was collected.
    """
    ensure_collection_allowed(allow_unredacted)
    limits = settings or load_collection_settings()

    def stage(context: StageContext) -> StageOutcome | None:
        database = context.database
        with database.session() as db:
            run = db.get(ProfileRun, context.run_id)
            identity = (
                db.scalar(select(SupplierIdentity).where(SupplierIdentity.id == run.identity_id))
                if run
                else None
            )
            if identity is None:
                return None
            record = IdentityRecord(
                identity.legal_name,
                identity.website,
                identity.country,
                identity.group_name,
                identity.group_website,
            )
            lei = (identity.registry_ids or {}).get("lei")
            natural_person = identity.natural_person
            redaction = identity_redaction(db, context.run_id)
            # Owner decision (3 Nov 2026): a natural person's name and address are hidden from the
            # provider, so with no website to anchor it the query would identify nobody.
            skip_retrieval = identity.natural_person and not identity.website
        retriever: RetrieveFn | None = None
        budget_reached = False
        if skip_retrieval:
            logger.info(
                "Run %s: the search for further sources was skipped, because the supplier is a "
                "natural person without a website and the query would identify nobody.",
                context.run_id,
            )
        elif context.providers is not None:
            if context.providers.retrieval_chosen:
                # A configuration the administrator chose is never silently done without (#48):
                # the run pauses here, before any request. An unusable default does not pause it.
                try:
                    context.providers.retrieval()
                except ProviderError as error:
                    raise DependencyUnavailable("retrieval_provider", error) from None
            search = make_retriever(
                context.providers,
                prompt_set or load_prompt_set(),
                gate_for(database),
                redaction,
                record,
                context.call_context,
                limits.retrieval_focuses,
                concurrency=limits.retrieval_concurrency,
                low_value_hosts=limits.low_value_hosts,
                check_stop=context.check_stop,
            )

            def budgeted(lacking: list[str], excluded: tuple[str, ...] = ()) -> list[str]:
                nonlocal budget_reached
                try:
                    found = search(lacking, excluded)
                    if getattr(found, "budget_exhausted", False):
                        budget_reached = True
                    return found
                except RunBudgetExhausted:
                    # The call was not made (#30). The failure log says so, the collected
                    # sources are kept, and the run ends `partial` once they are stored.
                    budget_reached = True
                    raise RetrievalFailed("attempt_cap", BUDGET_MESSAGE) from None

            retriever = budgeted

        # The official registers first (#142): stored before anything else, so the extraction
        # reads them first. One is unavailable: the run goes on, and the failure log says so.
        def store_register(source: SourceRecord) -> None:
            store_source(database, context.run_id, context.organisation_id, source)

        lei = lei if isinstance(lei, str) else None
        register_failures = [
            failure
            for failure in (
                store_gleif_source(lei, store_register, register_fetch),
                store_french_source(lei, natural_person, store_register, register_fetch),
            )
            if failure
        ]
        # Every outbound request of the run, permission checks included, passes this budget.
        budget = RequestBudget(limits.max_requests, limits.max_domains)
        limiter = DomainRateLimiter(database, limits.min_delay_seconds, context.check_stop)
        client = (
            client_factory(before_request=budget, slot=limiter.slot)
            if client_factory
            else build_client(contact_url, before_request=budget, slot=limiter.slot)
        )
        with client:
            fetcher = PermittedFetcher(
                client,
                DatabaseSuppressionList(database),
                partial(record_permission, database, context.run_id, context.organisation_id),
                never_contact=limits.never_contact_hosts,
            )

            def store(source: SourceRecord) -> None:
                store_source(database, context.run_id, context.organisation_id, source)

            collector = Collector(fetcher, limits, store, check_stop=context.check_stop)
            result = collector.collect(
                record.website,
                record.legal_name,
                retriever,
                record.group_name,
                # Without a website of its own, the entity's group website is crawled (#229).
                record.group_website,
            )
        with database.session() as db:
            run = db.get(ProfileRun, context.run_id)
            if run is not None:
                run.identity_to_verify = result.identity_to_verify
            # A stage executed again replaces its log instead of doubling it.
            db.execute(delete(RunFailure).where(RunFailure.run_id == context.run_id))
            failures = [*register_failures, *result.failures]
            for position, failure in enumerate(failures):
                db.add(
                    RunFailure(
                        organisation_id=context.organisation_id,
                        run_id=context.run_id,
                        position=position,
                        url=failure.url[:2000] if failure.url else None,
                        strategy=failure.strategy,
                        kind=failure.kind,
                        next_strategy=failure.next_strategy,
                        message=failure.message,
                    )
                )
            db.commit()
        logger.info(
            "Collected %d sources for run %s (%d skipped, %d attempts, %d duplicates)",
            len(result.sources),
            context.run_id,
            len(result.skipped),
            result.attempts,
            # Pages and PDFs not stored because their text was identical to a kept one (#191).
            collector.duplicates,
        )
        if budget_reached:
            # Not "insufficient sources": the search for further sources was not made, so
            # nothing is known about what exists (and the run counts against the quota).
            raise RunBudgetExhausted
        # Every strategy failed and nothing usable exists: not counted against the quota.
        return None if result.sources else "insufficient_sources"

    return stage
