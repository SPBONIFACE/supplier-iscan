"""Collects the key pages and linked PDF reports of one supplier website (spec F2).

Every request goes through `PermittedFetcher` (permissions of #17, guarded client of #15), whose
client applies the per-domain rate limit (`app.collection.limiter`, #96). What is collected is
handed to `store`, the single source-storage function; this module never writes a source itself.
"""

import logging
import re
import time
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any
from urllib.parse import unquote, urldefrag, urljoin, urlsplit

from app.collection.budget import DomainLimitReached, RequestLimitReached
from app.collection.failures import (
    DOMAIN_CAP_MESSAGE,
    REQUEST_CAP_MESSAGE,
    Failure,
    Kind,
    RetrievalFailed,
    Strategy,
    make_failure,
)
from app.collection.html_text import parse_html
from app.collection.identity import name_appears
from app.collection.pages import PAGE_KINDS, classify
from app.collection.pdf import extract_pdf
from app.collection.settings import CollectionSettings, host_matches
from app.collection.sitemap import parse_sitemap
from app.collection.source_store import SourceRecord
from app.crawl import PermittedFetcher
from app.crawl.permissions import domain_of
from app.db import utc_now
from app.http_client import NETWORK_ERRORS, FetchError, FetchTimeoutError

logger = logging.getLogger(__name__)

RETRYABLE: tuple[type[Exception], ...] = (*NETWORK_ERRORS, FetchTimeoutError)
PER_KIND = 2  # pages kept per kind (for example two sustainability pages)
RETRY_STATUSES = (429, 500, 502, 503, 504)
# The longest wait between two attempts, a `Retry-After` included: a site that asks for more is
# given up on after its retries, it never holds the collection (#185).
MAX_BACKOFF_SECONDS = 10.0
# The lacking page kinds (empty when the website gave every kind: independent sources are then
# asked for) and the domains to leave out (they blocked or did not answer in this run) in; the
# addresses the retrieval provider cited (best first) out.
RetrieveFn = Callable[[list[str], tuple[str, ...]], list[str]]
# A fetch outcome that closes the whole domain for the rest of the run (#181): its other pages are
# neither requested nor logged. "disallowed" (one path refused by robots.txt) does not close it.
REFUSED_KINDS = ("bot_check", "blocked_by_robots", "crawl_rules_unreadable")
CLOSING_STATUSES = ("blocked", "excluded", "not_crawled")


# GLEIF is read through its interface before the crawl (`app.collection.gleif_source`). An address
# on these hosts is raw data or a page drawn by a script: there is nothing to read.
GLEIF_HOSTS = ("api.gleif.org", "search.gleif.org")


class RetrievedAddresses(list[str]):
    """The merged addresses of a retrieval step made of several requests. `failures` are the
    requests that failed (each recorded like a failed retrieval, the others still ran);
    `budget_exhausted` is set when the run's cost budget stopped the remaining requests."""

    def __init__(self, urls: list[str]) -> None:
        super().__init__(urls)
        self.failures: list[RetrievalFailed] = []
        self.budget_exhausted = False


HTML_TYPES = ("text/html", "application/xhtml+xml", "text/plain")
SKIPPED_EXTENSIONS = (
    ".jpg", ".jpeg", ".png", ".gif", ".svg", ".webp", ".zip", ".mp4", ".mp3", ".css", ".js",
    ".xml", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
)  # fmt: skip
PER_PAGE_LINKED_PDFS = 2  # PDFs followed from one retrieved third-party page
FINANCIAL_WORDS = (
    "annual report", "annual accounts", "financial statements", "accounts", "jahresabschluss",
    "geschäftsbericht", "geschaeftsbericht", "bilanz", "comptes annuels", "rapport annuel",
    "bilan",
)  # fmt: skip
FINANCIAL_WORDS_HYPHENATED = tuple(w.replace(" ", "-") for w in FINANCIAL_WORDS if " " in w)
FILED_ACCOUNTS_NAME = re.compile(r"(?<![a-z])ea[-_]?\d{4}")  # a file name such as EA2025.pdf


@dataclass
class CollectionResult:
    sources: list[SourceRecord] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  # URLs not collected, with the reason logged
    failures: list[Failure] = field(default_factory=list)  # the failure log (spec F2)
    identity_to_verify: bool = False
    attempts: int = 0  # requests made for content, retries included (never above the cap)


def _status_kind(status: str) -> Kind:
    """The failure kind of a fetch that was not made or not read. Crawl rules that could not be
    read are not rules that forbid (Q16); a bot check is not a crawl rule (#181)."""
    if status == "not_crawled":
        return "crawl_rules_unreadable"
    if status == "blocked":
        return "bot_check"
    return "blocked_by_robots"


def _cut(text: str, limit: int) -> str:
    """`text` up to `limit` characters, cut at a line or a space when there is one in the last
    tenth."""
    head = text[:limit]
    cut = max(head.rfind("\n"), head.rfind(" "))
    return head[:cut] if cut > limit * 9 // 10 else head


def same_text_key(text: str) -> str:
    """The text with its whitespace normalised: two sources with the same key have identical
    content (#191), whatever their addresses."""
    return " ".join(text.split())


def _host(url: str) -> str:
    host = domain_of(url)
    return host.removeprefix("www.")


def _is_pdf(url: str) -> bool:
    return url.lower().split("?", 1)[0].endswith(".pdf")


SAMPLE_WORDS = frozenset(
    {"exemple", "exemples", "example", "examples", "sample", "samples", "specimen"}
    | {"modele", "modeles"}
)
SAMPLE_MESSAGE = "A sample document, not about the supplier; not read."
RESERVED_MESSAGE = (
    "Not fetched: the remaining slots are kept for sources outside the supplier's website."
)


def _is_sample(url: str) -> bool:
    """A sample document by its file name: a whole word part (split on non-letters) of the last
    path segment is a sample word. Host and directories never count."""
    name = unquote(urlsplit(url).path.rsplit("/", 1)[-1]).lower()
    name = "".join(c for c in unicodedata.normalize("NFD", name) if not unicodedata.combining(c))
    return any(part in SAMPLE_WORDS for part in re.split(r"[^a-z]+", name))


def _is_financial(url: str, anchor: str) -> bool:
    """The address or the anchor text names a financial document (English, French, German)."""
    address = unquote(url).lower()
    text = f"{address} {anchor.lower()}"
    if any(word in text for word in (*FINANCIAL_WORDS, *FINANCIAL_WORDS_HYPHENATED)):
        return True
    name = urlsplit(address).path.rsplit("/", 1)[-1]
    return bool(FILED_ACCOUNTS_NAME.search(name))


def _content_type(response: Any) -> str:
    raw = str(response.headers.get("content-type", ""))
    return raw.split(";", 1)[0].strip().lower()


class Collector:
    def __init__(
        self,
        fetcher: PermittedFetcher,
        settings: CollectionSettings,
        # Stores a source; it may return False when it did not store it (identical redacted
        # text, #191). Any other return value means stored.
        store: Callable[[SourceRecord], object],
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], datetime] = utc_now,
        check_stop: Callable[[], None] = lambda: None,
        known_texts: Iterable[str] = (),
        known_urls: Iterable[str] = (),
        closed_domains: Iterable[str] = (),
    ) -> None:
        """`known_texts`, `known_urls` and `closed_domains` are what an earlier step of the run
        kept and closed (the targeted search for empty fields, #191): a page with one of those
        texts is not stored, an address already stored is not requested, and a closed domain is
        neither requested nor asked of the retrieval provider."""
        self._fetcher = fetcher
        self._settings = settings
        self._store = store
        self._sleep = sleep
        self._now = now
        self._check_stop = check_stop
        self.result = CollectionResult()
        self._strategy: Strategy = "website"
        self._cap_logged = False
        self._final_url = ""  # address answered by the last successful `_fetch`
        self._requests_exhausted = False  # the ceiling on all outbound requests was reached
        self._domains_refused: set[str] = set()
        self._website_texts: list[str] = []
        self._kinds_found: set[str] = set()
        self._website_host = ""
        self._linked_pdfs = 0  # PDFs followed from retrieved third-party pages in this run
        # Domains closed for the rest of the run (#181): they blocked us (bot check, exclusion),
        # their crawl rules could not be read, or they did not answer. Logged once each.
        self._closed: set[str] = {d.lower().removeprefix("www.") for d in closed_domains}
        self._never_logged: set[str] = set()  # never-contact domains already logged (#186)
        self._no_answer: dict[str, int] = {}  # pages per domain that gave no answer
        # The texts kept in this run, whitespace normalised (#191): a page or PDF with the same
        # text is not stored again, and takes no retrieval or linked-PDF slot.
        self._kept_texts: set[str] = {same_text_key(text) for text in known_texts}
        self._known_urls: set[str] = set(known_urls)
        self.duplicates = 0  # pages and PDFs not stored: identical to a source already kept

    # -- failures ---------------------------------------------------------------------------

    def _fail(
        self, url: str | None, kind: Kind, status: int | None = None, message: str | None = None
    ) -> None:
        failure = make_failure(url, self._strategy, kind, status, message)
        logger.info(
            "Collection failure: url=%s strategy=%s kind=%s next=%s",
            url,
            failure.strategy,
            kind,
            failure.next_strategy,
        )
        self.result.failures.append(failure)

    # -- fetching ---------------------------------------------------------------------------

    def _is_closed(self, url: str) -> bool:
        try:
            host = _host(url)
        except ValueError:
            return False
        return any(host == d or host.endswith("." + d) for d in self._closed)

    def _never_contacted(self, url: str, *, log: bool = True) -> bool:
        """The address is on a domain whose terms forbid automated collection (#186). It is not
        requested, takes no slot and counts against no ceiling; one failure-log row per domain,
        none (`log=False`) for a mere suggestion of the retrieval provider: nothing was tried."""
        try:
            host = _host(url)
        except ValueError:
            return False
        if not host_matches(host, self._settings.never_contact_hosts):
            return False
        if log and host not in self._never_logged:
            self._never_logged.add(host)
            self._fail(url, "not_contacted")
        return True

    def _close(self, url: str) -> None:
        try:
            self._closed.add(_host(url))
        except ValueError:
            pass

    def _no_answer_from(self, url: str) -> None:
        """A page gave no answer after its retries. The domain closes when it was the home page
        or the second such page of the domain: one slow document alone does not close it."""
        try:
            host = _host(url)
        except ValueError:
            return
        self._no_answer[host] = self._no_answer.get(host, 0) + 1
        if urlsplit(url).path in ("", "/") or self._no_answer[host] >= 2:
            self._closed.add(host)

    def _fetch(self, url: str, max_bytes: int) -> Any:
        """The response of `url`, or None (refused, too large, not found, or failing after the
        retries). The client waits for the domain's slot; this backs off between retries.
        Every request counts as an attempt; none is made beyond the cap of the run. A domain
        closed earlier in the run is not requested again, and not logged again (#181)."""
        if self._never_contacted(url):
            return self._skip(url)
        if self._is_closed(url):
            return self._skip(url)
        attempts = self._settings.retries + 1
        kind: Kind = "unreachable"
        status = None
        for attempt in range(attempts):
            self._check_stop()
            if self._requests_exhausted:
                return self._skip(url)
            if self.result.attempts >= self._settings.max_attempts:
                if not self._cap_logged:
                    self._cap_logged = True
                    self._fail(None, "attempt_cap")
                return self._skip(url)
            self.result.attempts += 1
            try:
                result = self._fetcher.fetch(url, max_bytes=max_bytes)
            except RETRYABLE as error:
                logger.warning("Fetch of %s failed (%s)", url, type(error).__name__)
                kind = "timeout" if isinstance(error, FetchTimeoutError) else "unreachable"
                result = None
            except RequestLimitReached:
                self._request_ceiling()
                return self._skip(url)
            except DomainLimitReached as error:
                if not self._domains_refused:  # one row for the ceiling, not one per address
                    self._domains_refused.add(error.domain)
                    self._fail(url, "attempt_cap", message=DOMAIN_CAP_MESSAGE)
                return self._skip(url)
            except FetchError as error:  # refused by the guard: not retried
                logger.info("Fetch of %s refused (%s)", url, type(error).__name__)
                return self._skip(url, "refused")
            delay = self._settings.backoff_seconds * 2**attempt
            if result is not None:
                if result.status == "too_large":
                    logger.warning("Skipped %s: %s bytes exceeds %s", url, result.size, max_bytes)
                    return self._skip(url, "too_large")
                if result.status == "never_contacted":  # a redirect hop (#186)
                    self._never_contacted(result.final_url or url)
                    return self._skip(url)
                if result.status != "fetched":
                    logger.info("Not fetched: %s (%s)", url, result.status)
                    if result.status in CLOSING_STATUSES:
                        self._close(url)
                    return self._skip(url, _status_kind(result.status))
                status = result.response.status_code
                if status not in RETRY_STATUSES:
                    if status >= 400:
                        logger.info("Not collected: %s answered %s", url, status)
                        return self._skip(url, "http_error", status)
                    self._final_url = result.final_url or url
                    return result.response
                kind = "http_error"
                retry_after = result.response.headers.get("retry-after", "")
                if retry_after.isdigit():
                    delay = max(delay, float(retry_after))
            if attempt + 1 < attempts:
                pause = min(delay, MAX_BACKOFF_SECONDS)
                logger.info(
                    "Retrying %s in %.0f s (attempt %d of %d, %s)",
                    url,
                    pause,
                    attempt + 2,
                    attempts,
                    kind,
                )
                self._sleep(pause)
        logger.warning("Gave up on %s after %d attempts", url, attempts)
        if kind in ("timeout", "unreachable"):
            self._no_answer_from(url)
        return self._skip(url, kind, status)

    def _request_ceiling(self) -> None:
        """The ceiling on all requests was reached: logged once, nothing more is requested."""
        if not self._requests_exhausted:
            self._requests_exhausted = True
            logger.warning("Collection reached its limit of requests; going on with what it has")
            self._fail(None, "attempt_cap", message=REQUEST_CAP_MESSAGE)

    def _skip(
        self,
        url: str,
        kind: Kind | None = None,
        status: int | None = None,
        message: str | None = None,
    ) -> Any:
        """Record a URL as not collected (with the failure when it has a kind); returns None,
        for `return self._skip(url)`."""
        self.result.skipped.append(url)
        if kind is not None:
            self._fail(url, kind, status, message)
        return None

    # -- discovery --------------------------------------------------------------------------

    def _sitemap_urls(self, home: str) -> list[str]:
        settings = self._settings
        if self._is_closed(home) or self._never_contacted(home):
            return []
        queue = [urljoin(home, "/sitemap.xml")]
        try:
            permission = self._fetcher.permission(home)
        except RequestLimitReached:
            self._request_ceiling()
            return []
        except DomainLimitReached:
            return []
        if self._is_closed(home) or permission.decision != "allowed":
            return []  # a closed or refused domain: its sitemaps are neither fetched nor logged
        robots = permission.robots
        if robots is not None:
            queue = [*(s for s in robots.sitemaps if _host(s) == _host(home)), *queue]
        seen: set[str] = set()
        urls: list[str] = []
        self._strategy = "sitemap"
        while queue and len(seen) < settings.max_sitemaps:
            url = queue.pop(0)
            if url in seen:
                continue
            seen.add(url)
            response = self._fetch(url, settings.max_sitemap_bytes)
            if response is None:
                continue
            sitemap = parse_sitemap(
                response.content,
                settings.max_sitemap_bytes,
                settings.max_sitemap_urls,
            )
            urls.extend(sitemap.urls[: settings.max_sitemap_urls - len(urls)])
            queue.extend(c for c in sitemap.children if _host(c) == _host(home))
        return urls

    def _absolute(self, base: str, href: str, home: str) -> str | None:
        try:
            url, _fragment = urldefrag(urljoin(base, href.strip()))
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or _host(url) != _host(home):
                return None
        except ValueError:
            return None
        return url

    def _link(self, base: str, href: str, home: str) -> str | None:
        """A link of a page of the website: an address of the website, or a PDF wherever it is
        hosted (a PDF linked from the supplier's website is its own claim, owner decision 27 Oct
        2026; it is still fetched through the permission checks and the ceilings of the run)."""
        url = self._absolute(base, href, home)
        if url:
            return url
        try:
            other, _fragment = urldefrag(urljoin(base, href.strip()))
            if urlsplit(other).scheme in ("http", "https") and _is_pdf(other):
                return other
        except ValueError:
            pass
        return None

    # -- the run ----------------------------------------------------------------------------

    def collect(
        self,
        website: str | None,
        legal_name: str,
        retrieve: RetrieveFn | None = None,
        group_name: str | None = None,
        group_website: str | None = None,
    ) -> CollectionResult:
        """The ladder: the website (home page, its links, the sitemaps), then the retrieval
        provider's addresses (`retrieve`), all under one cap of attempts. `website` is None when
        the identity has none.

        An entity without a website of its own whose parent group has one (#229): the group's
        website is crawled in its place, the same way and within the same limits. Its pages are
        the group's own claim, labelled at extraction (#195); they never confirm the entity's
        identity, so the "identity to verify" rule is the one of an entity without a website."""
        crawled = website or (group_website if group_name else None)
        if crawled:
            self._website_host = _host(crawled)
            self._crawl_website(crawled)
        website_texts = list(self._website_texts) if website else []
        website_sources = len(self.result.sources) if website else 0
        if retrieve is not None and not self._requests_exhausted:
            self._retrieve(retrieve)
        # Identity (spec F1, owner decision D-065). Nothing found at all: the run ends
        # insufficient_sources and is not flagged. The website gave no source but others were
        # found: flagged, nothing has confirmed the identity. Otherwise, flagged when the name is
        # on none of the website's texts.
        if not self.result.sources:
            self.result.identity_to_verify = False
        elif website_sources == 0:
            self.result.identity_to_verify = True
        else:
            # The website of the entity's group names the group, not the entity (#195).
            self.result.identity_to_verify = not name_appears(legal_name, website_texts) and not (
                group_name and name_appears(group_name, website_texts)
            )
        return self.result

    def search_gaps(self, retrieve: RetrieveFn) -> int:
        """The targeted search for empty fields (#191): ONE retrieval request (`retrieve`), and
        at most `max_retrieval_urls` of its addresses read under every rule of `_retrieve`
        (permissions, never-contact hosts, closed domains, ceilings, identical texts). Linked
        PDFs are followed only within `max_linked_pdfs` (0 for this search). Returns the number
        of addresses read."""
        return self._retrieve(retrieve, rounds=1)

    def _retrieve(self, retrieve: RetrieveFn, rounds: int = 2) -> int:
        """Addresses from the retrieval provider, fetched and stored like any source. Only the
        addresses are used: the provider's answer text and snippets are never stored.

        Domains closed in this run (#181) are named to the provider as excluded, and their
        addresses are skipped without a request, a log row or a slot: only addresses actually
        tried count against `max_retrieval_urls`. When the website gave no source, its unused
        pages go to third-party sources (`crawl_pages` more). When a domain closes during the
        step and too few third-party sources were found, the provider is asked once more,
        without the closed domains (`rounds` 2). An address whose text is identical to a source
        already kept takes no slot (#191). Returns the number of addresses tried."""
        self._strategy = "retrieval"
        lacking = [kind for kind in PAGE_KINDS if kind not in self._kinds_found]
        budget = self._settings.max_retrieval_urls
        if self._website_host and not self.result.sources:
            budget += self._settings.crawl_pages
        seen = {record.url for record in self.result.sources} | self._known_urls
        tried = 0
        found_before = len(self.result.sources)
        excluded: tuple[str, ...] = ()
        for round_number in range(rounds):
            if round_number == 1:
                found = len(self.result.sources) - found_before
                if (
                    self._requests_exhausted
                    or tried >= budget
                    or found >= self._settings.reserved_independent
                    or not self._closed - set(excluded)
                ):
                    return tried
            excluded = tuple(sorted({*self._settings.never_contact_hosts, *self._closed}))
            # Also when nothing is lacking: the provider is then asked for independent sources.
            self._check_stop()
            try:
                urls = retrieve(lacking, excluded)
            except RetrievalFailed as error:
                self._fail(None, error.kind, message=error.message)
                return tried
            for failed in getattr(urls, "failures", []):
                self._fail(None, failed.kind, message=failed.message)
            crawl_full = len(self.result.sources) >= self._settings.crawl_pages
            usable: list[str] = []
            for url in urls:
                if url in seen:
                    continue
                seen.add(url)
                if urlsplit(url).scheme not in ("http", "https"):
                    self._skip(url, "refused")
                    continue
                if self._never_contacted(url, log=False) or self._is_closed(url):
                    self._skip(url)
                    continue
                if host_matches(_host(url), GLEIF_HOSTS):  # read directly, no failure to log
                    self._skip(url)
                    continue
                usable.append(url)
            for url in self._independent_first(usable):
                if tried >= budget or self._requests_exhausted:
                    break
                if self._is_closed(url):  # closed by an earlier address of this step
                    self._skip(url)
                    continue
                if crawl_full and not self._third_party(url):
                    # The reserved slots are for addresses outside the supplier's website.
                    self._skip(url, "refused", message=RESERVED_MESSAGE)
                    continue
                failures_before = len(self.result.failures)
                closed_before = set(self._closed)
                duplicates_before = self.duplicates
                links = None
                if url.lower().split("?", 1)[0].endswith(".pdf"):
                    self._take_pdf(url)
                else:
                    links = self._take_page(url)
                duplicate = self.duplicates > duplicates_before
                if not duplicate and not self._refused_site(failures_before, closed_before):
                    tried += 1  # an identical text takes no slot: the next address is read
                if links and not duplicate and self._third_party(self._final_url or url):
                    self._follow_linked_pdfs(self._final_url or url, links)
        return tried

    def _refused_site(self, failures_before: int, closed_before: set[str]) -> bool:
        """The address just tried was refused by its domain (bot check, robots.txt, unreadable
        crawl rules) or closed the domain for no answer: it takes no source slot (#182)."""
        new = self.result.failures[failures_before:]
        return bool(self._closed - closed_before) or any(f.kind in REFUSED_KINDS for f in new)

    def _third_party(self, url: str) -> bool:
        own = self._website_host
        host = _host(url)
        return not (own and (host == own or host.endswith("." + own)))

    def _follow_linked_pdfs(self, page: str, links: list[tuple[str, str]]) -> None:
        """The PDFs a retrieved third-party page links and hosts itself, financial documents
        first (at most 2 per page and `max_linked_pdfs` per run). Each is stored as linked from
        the page; its source type is decided by its own address."""
        host = _host(page)
        candidates: list[tuple[str, str]] = []
        for href, anchor in links:
            try:
                url, _fragment = urldefrag(urljoin(page, href.strip()))
                ok = urlsplit(url).scheme in ("http", "https") and _host(url) == host
            except ValueError:
                continue
            if ok and _is_pdf(url) and all(url != c[0] for c in candidates):
                candidates.append((url, anchor))
        candidates.sort(key=lambda c: not _is_financial(*c))  # stable: page order inside a rank
        taken = 0
        for url, _anchor in candidates:
            if taken >= PER_PAGE_LINKED_PDFS or self._linked_pdfs >= self._settings.max_linked_pdfs:
                break
            if _is_sample(url):
                if not self._already_kept(url):
                    self._skip(url, "not_a_page", message=SAMPLE_MESSAGE)
                continue
            if self._requests_exhausted or self._already_kept(url):
                continue
            if self._take_pdf(url, page) is not None:
                taken += 1
                self._linked_pdfs += 1

    def _independent_first(self, urls: list[str]) -> list[str]:
        """The addresses with at most one on the supplier's own domain when the website crawl
        already produced sources; the others keep their order and take the remaining slots."""
        own = self._website_host
        if not own or not any(_host(r.url) == own for r in self.result.sources):
            return urls
        kept: list[str] = []
        own_taken = 0
        for url in urls:
            try:
                host = _host(url)
            except ValueError:
                host = ""
            if host == own or host.endswith("." + own):
                own_taken += 1
                if own_taken > 1:
                    continue
            kept.append(url)
        return kept

    def _crawl_website(self, website: str) -> None:
        settings = self._settings
        parts = urlsplit(website)
        home = f"{parts.scheme}://{parts.netloc}/"
        pdf_links: list[str] = []
        linked_from: dict[str, str] = {}  # a PDF's address -> the page that linked to it
        ranked: dict[str, list[str]] = {kind: [] for kind in PAGE_KINDS}
        self._strategy = "website"

        def add_candidate(url: str, anchor: str = "", page: str | None = None) -> None:
            kind = classify(url, anchor)
            if _is_pdf(url):
                if url not in pdf_links:
                    pdf_links.append(url)
                if page:
                    linked_from.setdefault(url, page)
            elif kind and kind != "home" and url not in ranked[kind]:
                if not urlsplit(url).path.lower().endswith(SKIPPED_EXTENSIONS):
                    ranked[kind].append(url)

        def take_page(url: str) -> list[tuple[str, str]]:
            return self._take_page(url) or []

        # The home page, its links, then the sitemaps.
        links = take_page(home)
        for href, anchor in links:
            url = self._link(home, href, home)
            if url:
                add_candidate(url, anchor, home)
        for url in self._sitemap_urls(home):
            checked = self._absolute(home, url, home)
            if checked:
                add_candidate(checked)
        self._strategy = "website"

        budget = settings.crawl_pages - len(self.result.sources)
        chosen: list[str] = []
        for rank in range(PER_KIND):  # first one of each kind, then the second ones
            for kind in PAGE_KINDS[1:]:
                if rank < len(ranked[kind]) and ranked[kind][rank] != home:
                    chosen.append(ranked[kind][rank])
        for url in chosen[: max(budget, 0)]:
            for href, _anchor in take_page(url):
                absolute = self._link(url, href, home)
                if absolute and _is_pdf(absolute):
                    add_candidate(absolute, page=url)

        samples = [u for u in pdf_links if _is_sample(u)]
        for url in samples:
            self._skip(url, "not_a_page", message=SAMPLE_MESSAGE)
        pdf_links = [u for u in pdf_links if u not in samples]
        limit = min(settings.max_pdfs, max(settings.crawl_pages - len(self.result.sources), 0))
        taken = 0
        for url in pdf_links:
            if taken >= limit:
                break
            duplicates_before = self.duplicates
            self._take_pdf(url, linked_from.get(url))
            if self.duplicates == duplicates_before:
                taken += 1  # a PDF identical to one already kept takes no slot (#191)

    def _take_page(self, url: str) -> list[tuple[str, str]] | None:
        """Fetch and store one page; the links found on it, or None when it could not be read."""
        response = self._fetch(url, self._settings.max_page_bytes)
        if response is None:
            return None
        final = self._final_url  # after redirects: the source is what was answered there
        content_type = _content_type(response)
        if content_type and content_type not in HTML_TYPES:
            logger.info("Not a page: %s is %s", url, content_type)
            self._skip(url, "not_a_page")
            return None
        page = parse_html(response.content, response.headers.get("content-type", ""))
        if not page.text:
            logger.info("Empty content: %s", url)
            self._skip(url, "empty_content")
            return page.links
        if final != url and self._already_kept(final):
            return page.links
        self._keep(SourceRecord(final, self._now(), content_type or "text/html", page.text))
        return page.links

    def _take_pdf(self, url: str, linked_from: str | None = None) -> str | None:
        response = self._fetch(url, self._settings.max_pdf_bytes)
        if response is None:
            return None
        final = self._final_url
        content = response.content
        if _content_type(response) != "application/pdf" and not content.startswith(b"%PDF-"):
            logger.info("Not a PDF: %s", url)
            self._skip(url, "not_a_page")
            return None
        pdf = extract_pdf(content, self._settings.max_pdf_pages)
        if not pdf.text:
            logger.info("Empty content: %s", url)
            self._skip(url, "empty_content")
            return None
        if final != url and self._already_kept(final):
            return pdf.text
        # A PDF linked from the supplier's page stays the supplier's own claim wherever it is
        # hosted (owner decision, 27 Oct 2026), but only for the address that was linked: when
        # the link redirects to another host, the text is that host's, so the link is dropped
        # and the final address alone decides the source type.
        if linked_from and _host(final) != _host(url):
            linked_from = None
        if not self._keep(
            SourceRecord(final, self._now(), "application/pdf", pdf.text, pdf.author, linked_from)
        ):
            return None  # identical to a source already kept: not stored, no slot (#191)
        return pdf.text

    def _already_kept(self, url: str) -> bool:
        return url in self._known_urls or any(record.url == url for record in self.result.sources)

    def _keep(self, record: SourceRecord) -> bool:
        """Store the record, cut at `max_source_chars`. A text identical (whitespace normalised)
        to a source already kept in the run is not stored (#191): checked here, before the store
        function redacts, so it costs no redaction. Returns whether it was stored."""
        limit = self._settings.max_source_chars
        if len(record.text) > limit:
            logger.warning("Source text cut from %d to %d characters", len(record.text), limit)
            record = replace(record, text=_cut(record.text, limit))
        key = same_text_key(record.text)
        if key in self._kept_texts:
            self.duplicates += 1
            logger.info("Not stored: the text is identical to a source already kept")
            return False
        if self._store(record) is False:
            # The store function found the redacted text identical to a stored source (#191).
            self.duplicates += 1
            return False
        self._kept_texts.add(key)
        self.result.sources.append(record)
        if self._strategy != "retrieval":
            self._website_texts.append(record.text)
        kind = classify(record.url)
        if kind:
            self._kinds_found.add(kind)
        return True
