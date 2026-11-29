"""The retrieval step of collection (spec F2, Integrations, LLM features: Retrieval).

The retrieval provider gets the identity record (legal name, website, country) and the field
groups still lacking evidence, as text that passed the redaction gate (#19; for a natural person
the name and address are redacted). It returns addresses. Only the addresses leave this module:
the collector fetches each one through `PermittedFetcher` and stores it like a crawled source. The
answer text and the snippets are never stored and never become a fact; a snippet only ranks.
A provider outage or an unusable answer raises `RetrievalFailed` (logged, the run continues);
`RedactionUnavailable` is not caught: it fails closed and the run pauses.
"""

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from urllib.parse import urlsplit

from pydantic import ValidationError

from app.collection.collector import RetrievedAddresses, RetrieveFn
from app.collection.failures import RetrievalFailed
from app.collection.identity import LEGAL_FORMS, fold
from app.collection.pages import classify
from app.collection.settings import LOW_VALUE_HOSTS
from app.collection.source_store import IdentityRedaction
from app.countries import country_name
from app.limits.budget import RunBudgetExhausted
from app.prompts import PromptSet
from app.providers import (
    ProviderCallError,
    ProviderError,
    Providers,
    RetrievalClient,
    RetrievalRequest,
    RetrievedUrl,
    StructuredOutputInvalid,
)
from app.providers.failures import validation_detail
from app.providers.metering import CallContext
from app.redaction import RedactionGate
from app.runs.stages import RunStopped

logger = logging.getLogger(__name__)

PROMPT_ID = "retrieval"

# Waits before the first and the second retry of a rate-limited request when the provider sent no
# `Retry-After`; when it did, its delay is used (capped by the provider module).
RATE_LIMIT_WAITS = (2.0, 4.0)


# Addresses asked of the provider client per request. The collector's own selection (one own-domain
# address, `max_retrieval_urls`) runs afterwards, so the client must not cut the answer to its
# default of 10 in raw search order, where the supplier's own pages come first (#156).
RETRIEVAL_CANDIDATES = 40


# Asked when the website gave every page kind: sources other than the supplier's own pages.
INDEPENDENT_REQUEST = (
    "No field group lacks evidence on the supplier's own website. Return independent sources "
    "only: official registers, certification bodies, news and trade press. Not further pages "
    "of the supplier's own website."
)


# Asked when a domain blocked or did not answer in this run (#181): its pages would only fail again,
# so the provider is told to leave it out; when it is the supplier's own website, the provider is
# asked for third-party sources instead.
EXCLUDED_LINE = "Do not return addresses on these domains (they could not be read): {domains}"
OWN_SITE_UNREADABLE_REQUEST = (
    "The supplier's own website could not be read. Return third-party sources only: official "
    "registers and filed accounts, trade press, certification bodies, industry directories, and "
    "customer or partner announcements."
)


# One line per focus, sent to the provider inside the supplier data text.
FOCUS_LINES = {
    "registers": (
        "Focus: official registers and filed accounts (company, lobby or transparency "
        "registers, filed annual accounts or annual report)"
    ),
    "certifications": "Focus: certification bodies' listings of certified companies",
    "news": (
        "Focus: news and trade press of the last two years (investments, plants, acquisitions, "
        "customers)"
    ),
    "customers": "Focus: pages naming the supplier's customers or brand partners",
}


@dataclass(frozen=True)
class IdentityRecord:
    legal_name: str
    website: str | None
    country: str | None
    group_name: str | None = None
    group_website: str | None = None


# Asked when the entity belongs to a group (#195): evidence about each, the group's marked as such.
GROUP_REQUEST = (
    "The supplier is an entity of the group named above. Return evidence about the supplier "
    "entity itself and about its group."
)


# The targeted search for empty fields (#191): the one line naming the fields still empty after
# extraction, by their English label and extraction hint. It replaces the line on the lacking
# field groups; the supplier lines and the excluded domains are as in every request.
GAP_LINE = (
    "Return sources that state these facts about the supplier; no public evidence of them was "
    "found yet: {fields}"
)


def gap_fields_text(fields: list[tuple[str, str]]) -> str:
    """The fields of the gap line: "label (extraction hint)", separated by semicolons."""
    return "; ".join(f"{label} ({hint.strip().rstrip('.')})" for label, hint in fields)


def _on(host: str, domains: tuple[str, ...]) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def _supplier_text(
    identity: IdentityRecord,
    lacking: list[str],
    focus: str | None = None,
    excluded: tuple[str, ...] = (),
    gap_fields: str | None = None,
) -> str:
    # Quoted: unquoted, the name detector joins the name with the next line into one span that
    # the company protection does not cover, and the query loses the name (as in #176).
    lines = [f'Legal name: "{identity.legal_name}"']
    if identity.website:
        lines.append(f"Website: {identity.website}")
    if identity.country:
        name = country_name(identity.country)
        lines.append(
            f"Country: {name} ({identity.country})"
            if name != identity.country
            else f"Country: {name}"
        )
    if identity.group_name:
        lines.append(f'Parent group: "{identity.group_name}"')
        if identity.group_website:
            lines.append(f"Group website: {identity.group_website}")
        lines.append(GROUP_REQUEST)
    own = (urlsplit(identity.website).hostname or "") if identity.website else ""
    if gap_fields:
        lines.append(GAP_LINE.format(fields=gap_fields))
    elif own and _on(own.removeprefix("www."), excluded):
        lines.append(OWN_SITE_UNREADABLE_REQUEST)
    elif lacking:
        lines.append("Field groups lacking evidence: " + ", ".join(lacking))
    else:
        lines.append(INDEPENDENT_REQUEST)
    if excluded:
        lines.append(EXCLUDED_LINE.format(domains=", ".join(excluded)))
    if focus in FOCUS_LINES:
        lines.append(FOCUS_LINES[focus])
    return "\n".join(lines)


def significant_word(legal_name: str) -> str:
    """The first word of the folded legal name that is not a legal form ("" when none)."""
    for word in fold(legal_name).split():
        if word not in LEGAL_FORMS and len(word) > 1:
            return word
    return ""


def _low_value(url: str, hosts: tuple[str, ...]) -> bool:
    try:
        host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return False
    return bool(host) and _on(host, hosts)


def rank(
    urls: list[RetrievedUrl],
    lacking: list[str],
    legal_name: str = "",
    low_value_hosts: tuple[str, ...] = LOW_VALUE_HOSTS,
) -> list[str]:
    """The addresses, best first. Keys, in order: the address or snippet points at a lacking group;
    the snippet (the title) names the supplier (first significant word of the legal name); the host
    is not a low-value one (directories, never dropped). The snippet is used here only and is
    dropped; the sort is stable, so the provider's order decides between equals."""
    wanted = set(lacking)
    word = significant_word(legal_name)

    def key(item: RetrievedUrl) -> tuple[int, int, int]:
        named = bool(word) and f" {word} " in f" {fold(item.snippet)} "
        return (
            0 if classify(item.url, item.snippet) in wanted else 1,
            0 if named or not word else 1,
            1 if _low_value(item.url, low_value_hosts) else 0,
        )

    return [item.url for item in sorted(urls, key=key)]


def _round_robin(lists: list[list[str]]) -> list[str]:
    """The first address of each list, then the second of each, ...; a repeat is dropped."""
    merged: list[str] = []
    for position in range(max((len(items) for items in lists), default=0)):
        for items in lists:
            if position < len(items) and items[position] not in merged:
                merged.append(items[position])
    return merged


def make_retriever(
    providers: Providers,
    prompts: PromptSet,
    gate: RedactionGate,
    redaction: IdentityRedaction,
    identity: IdentityRecord,
    context: CallContext,
    focuses: tuple[str, ...] = (),
    *,
    concurrency: int = 2,
    low_value_hosts: tuple[str, ...] = LOW_VALUE_HOSTS,
    wait: Callable[[float], None] = time.sleep,
    check_stop: Callable[[], None] = lambda: None,
    gap_fields: str | None = None,
) -> RetrieveFn:
    """One request per focus (none: a single request without focus), at most `concurrency` at the
    same time. A request refused as rate-limited is retried twice, after the provider's
    `Retry-After` or else 2 s then 4 s (`wait`); `check_stop` is called after each wait. A focus
    whose request fails is reported in `failures` of the result (each with its own kind) and the
    others still run. With `gap_fields` (the targeted search for empty fields, #191, without
    focuses), the request names those fields instead of the lacking field groups."""

    def prepare(
        lacking: list[str], focus: str | None, excluded: tuple[str, ...]
    ) -> RetrievalRequest:
        """On the caller's thread: the redaction gate may read the database."""
        text = _supplier_text(identity, lacking, focus, excluded, gap_fields)
        rendered = prompts.render(PROMPT_ID, {"supplier": text})
        # Redacted before the call; a failure raises RedactionUnavailable and nothing is sent.
        query = gate.redact(
            rendered.data,
            person_names=redaction.person_names,
            addresses=redaction.addresses,
            company_names=redaction.company_names,
        )
        return RetrievalRequest(rendered.instructions, query, max_results=RETRIEVAL_CANDIDATES)

    def send(client: RetrievalClient, request: RetrievalRequest, lacking: list[str]) -> list[str]:
        """The provider call alone (it runs in a pool thread): no database session of the stage."""
        retries = 0
        while True:
            try:
                result = client.retrieve(request, context)
            except StructuredOutputInvalid:
                raise RetrievalFailed("invalid_response") from None
            except ProviderCallError as error:
                logger.warning("Retrieval provider call failed (%s)", error.kind)
                if error.kind == "rate_limited" and retries < len(RATE_LIMIT_WAITS):
                    wait(
                        error.retry_after
                        if error.retry_after is not None
                        else RATE_LIMIT_WAITS[retries]
                    )
                    retries += 1
                    check_stop()  # RunStopped propagates: no retry after a stop request
                    continue
                raise RetrievalFailed(
                    "invalid_response"
                    if error.kind == "invalid_response"
                    else "provider_unavailable"
                ) from None
            except ProviderError:
                logger.warning("Retrieval provider not usable")
                raise RetrievalFailed("provider_unavailable") from None
            except ValidationError as error:
                logger.warning("Retrieval answer invalid: fields=[%s]", validation_detail(error))
                raise RetrievalFailed("invalid_response") from None
            return rank(result.urls, lacking, identity.legal_name, low_value_hosts)

    def retrieve(lacking: list[str], focus: str | None, excluded: tuple[str, ...]) -> list[str]:
        request = prepare(lacking, focus, excluded)
        try:
            client = providers.retrieval()
        except ProviderError:
            logger.warning("Retrieval provider not usable")
            raise RetrievalFailed("provider_unavailable") from None
        return send(client, request, lacking)

    def retrieve_focused(lacking: list[str], excluded: tuple[str, ...] = ()) -> list[str]:
        if not focuses:
            return retrieve(lacking, None, excluded)
        # Prepared in order on this thread; only the provider calls run at the same time.
        prepared = [prepare(lacking, focus, excluded) for focus in focuses]
        try:
            client = providers.retrieval()
        except ProviderError:
            logger.warning("Retrieval provider not usable")
            raise RetrievalFailed("provider_unavailable") from None
        budget_ended = threading.Event()
        stopped = threading.Event()

        def run(request: RetrievalRequest) -> list[str]:
            if budget_ended.is_set():
                raise RunBudgetExhausted  # no request starts once the budget is exhausted (#30)
            if stopped.is_set():
                raise RunStopped
            try:
                return send(client, request, lacking)
            except RunBudgetExhausted:
                budget_ended.set()
                raise
            except RunStopped:
                stopped.set()
                raise

        answers: list[list[str]] = []
        failures: list[RetrievalFailed] = []
        exhausted = False
        with ThreadPoolExecutor(max_workers=max(1, min(concurrency, len(prepared)))) as pool:
            futures = [pool.submit(run, request) for request in prepared]
        for future in futures:  # in the configured order, whatever the order of arrival
            try:
                answers.append(future.result())
            except RetrievalFailed as error:
                failures.append(error)
            except RunBudgetExhausted:
                exhausted = True  # what was found is kept
            # RunStopped propagates
        if exhausted and not answers:
            raise RunBudgetExhausted
        merged = RetrievedAddresses(_round_robin(answers))
        merged.failures = failures
        merged.budget_exhausted = exhausted
        return merged

    return retrieve_focused
