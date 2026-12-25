"""Collection limits, read from environment variables (all optional; local defaults).

- `COLLECT_MAX_PAGES` (12): pages fetched per run, the home page included.
- `COLLECT_MAX_PDFS` (5): linked PDF reports fetched per run.
- `COLLECT_MAX_PAGE_BYTES` (2 MB): a page body is never read beyond this.
- `COLLECT_MAX_PDF_BYTES` (20 MB): a PDF is never downloaded beyond this.
- `COLLECT_MAX_PDF_PAGES` (200): pages of a PDF whose text is read.
- `COLLECT_MAX_SOURCE_CHARS` (200000): a source's text is cut here before it is redacted and
  stored (redaction of a long text takes minutes: 342 s without a line in the log, #185).
- `COLLECT_MIN_DELAY_SECONDS` (1): minimum delay between two requests to one domain,
  whichever worker process sends them (#96).
- `COLLECT_RETRIES` (2) and `COLLECT_BACKOFF_SECONDS` (1): retries of a failed fetch, with the
  delay doubling each time.
- `COLLECT_MAX_SITEMAPS` (5), `COLLECT_MAX_SITEMAP_URLS` (2000), `COLLECT_MAX_SITEMAP_BYTES`
  (2 MB, after decompression): caps on the (hostile) sitemaps.
- `COLLECT_MAX_ATTEMPTS` (60): requests for content per run, retries included, across every
  strategy and every address of the retrieval provider; none is made beyond it. The permission
  checks of a domain (robots.txt, TDM) are not attempts.
- `COLLECT_MAX_REQUESTS` (200): ALL outbound requests per run, permission checks, redirect hops
  and retries included; none is sent beyond it and the run continues with what it has.
- `COLLECT_MAX_DOMAINS` (25): distinct domains contacted per run; a further one is refused.
- `COLLECT_MAX_RETRIEVAL_URLS` (12): addresses of the retrieval provider fetched per run.
- `COLLECT_RETRIEVAL_FOCUSES` (`registers,certifications,news,customers`): the focuses of the
  retrieval step, one provider request each, merged in this order whatever the order of arrival
  (only these four names are known). Set to an empty value, it keeps a single, unfocused request.
- `COLLECT_RETRIEVAL_CONCURRENCY` (2): focused requests in flight at the same time (at least 1;
  1 sends them one after another; above the number of focuses, that number is used).
- `COLLECT_LOW_VALUE_HOSTS` (business directories and phone listings, see `LOW_VALUE_HOSTS`):
  comma-separated host suffixes; the retrieval ranking puts their addresses last, never drops
  them. An empty value disables the list.
- `COLLECT_NEVER_CONTACT_HOSTS` (`linkedin.com,pappers.fr`, #186): comma-separated host suffixes of
  sites that do not accept automated collection. A host matches when it equals a suffix or ends
  with "." and the suffix. Such a domain is named to the retrieval provider as excluded from the
  first request and is never requested (no robots.txt, no page); an empty value lists none.
- `COLLECT_RESERVED_INDEPENDENT` (6): page slots of `COLLECT_MAX_PAGES` kept for addresses outside
  the supplier's website; the website crawl stores at most `max_pages` minus this (never below 1).
- `COLLECT_MAX_LINKED_PDFS` (3): PDFs followed per run from retrieved pages of other sites.
- `COLLECT_GAP_SEARCH_URLS` (3): addresses read by the targeted search for empty fields (#191),
  made once per run after the extraction when a field declared `gap_search` is still empty; 0
  disables the search. It follows no linked PDF and sends at most 20 requests.
- `COLLECT_GAP_SEARCH_RESERVE_EUR` (0.50): the targeted search runs only while the run's
  recorded spend leaves this much of `RUN_BUDGET_EUR`, so that the assessment keeps its share.
The request timeout is `FETCH_TIMEOUT_SECONDS` of the HTTP client (#15).
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from app.config import ConfigurationError
from app.crawl.never_contact import host_matches

__all__ = ["CollectionSettings", "host_matches", "load_collection_settings"]

FOCUSES = ("registers", "certifications", "news", "customers")
LOW_VALUE_HOSTS = (
    "yellowpages.swiss", "local.ch", "search.ch", "kompass.com", "europages.com",
    "europages.ch", "europages.de", "europages.fr", "europages.co.uk", "cylex.ch",
    "cylex.de", "cylex.fr", "cylex.com", "dnb.com", "zoominfo.com", "opencorporates.com",
    "northdata.com", "firmenwissen.de", "wlw.de", "moneyhouse.ch", "bizapedia.com",
    "yelp.com", "yellowpages.com",
)  # fmt: skip
NEVER_CONTACT_HOSTS = ("linkedin.com", "pappers.fr")


@dataclass(frozen=True)
class CollectionSettings:
    max_pages: int = 12
    max_pdfs: int = 5
    max_page_bytes: int = 2_000_000
    max_pdf_bytes: int = 20_000_000
    max_pdf_pages: int = 200
    max_source_chars: int = 200_000
    min_delay_seconds: float = 1.0
    retries: int = 2
    backoff_seconds: float = 1.0
    max_sitemaps: int = 5
    max_sitemap_urls: int = 2000
    max_sitemap_bytes: int = 2_000_000
    max_attempts: int = 60
    max_retrieval_urls: int = 12
    max_requests: int = 200
    max_domains: int = 25
    max_linked_pdfs: int = 3
    reserved_independent: int = 6
    retrieval_focuses: tuple[str, ...] = FOCUSES
    retrieval_concurrency: int = 2
    low_value_hosts: tuple[str, ...] = LOW_VALUE_HOSTS
    never_contact_hosts: tuple[str, ...] = NEVER_CONTACT_HOSTS
    gap_search_urls: int = 3
    gap_search_reserve_eur: Decimal = Decimal("0.50")

    @property
    def crawl_pages(self) -> int:
        """Pages the website crawl may store; the rest of `max_pages` is reserved."""
        return max(self.max_pages - self.reserved_independent, 1)


def _number(env: Mapping[str, str], name: str, default: float, *, whole: bool) -> float:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw) if whole else float(raw)
    except ValueError as error:
        raise ConfigurationError(f"{name} must be a number") from error
    if value < 0 or value > 10_000_000_000:
        raise ConfigurationError(f"{name} is out of range")
    return value


def _focuses(env: Mapping[str, str], default: tuple[str, ...]) -> tuple[str, ...]:
    if "COLLECT_RETRIEVAL_FOCUSES" not in env:
        return default
    names = tuple(
        n.strip().lower() for n in env["COLLECT_RETRIEVAL_FOCUSES"].split(",") if n.strip()
    )
    unknown = [n for n in names if n not in FOCUSES]
    if unknown:
        raise ConfigurationError("COLLECT_RETRIEVAL_FOCUSES has an unknown focus")
    return tuple(dict.fromkeys(names))


def _host_list(env: Mapping[str, str], name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    if name not in env:
        return default
    names = (n.strip().lower().lstrip(".") for n in env[name].split(","))
    return tuple(dict.fromkeys(n for n in names if n))


def _euros(env: Mapping[str, str], name: str, default: Decimal) -> Decimal:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = Decimal(raw)
    except InvalidOperation as error:
        raise ConfigurationError(f"{name} must be a number") from error
    if not value.is_finite() or value < 0 or value > 100_000:
        raise ConfigurationError(f"{name} is out of range")
    return value


def _concurrency(env: Mapping[str, str], default: int) -> int:
    value = int(_number(env, "COLLECT_RETRIEVAL_CONCURRENCY", default, whole=True))
    if value < 1:
        raise ConfigurationError("COLLECT_RETRIEVAL_CONCURRENCY must be at least 1")
    return value


def load_collection_settings(environ: Mapping[str, str] | None = None) -> CollectionSettings:
    env = os.environ if environ is None else environ
    d = CollectionSettings()

    def whole(name: str, default: int) -> int:
        return int(_number(env, name, default, whole=True))

    return CollectionSettings(
        max_pages=whole("COLLECT_MAX_PAGES", d.max_pages),
        max_pdfs=whole("COLLECT_MAX_PDFS", d.max_pdfs),
        max_page_bytes=whole("COLLECT_MAX_PAGE_BYTES", d.max_page_bytes),
        max_pdf_bytes=whole("COLLECT_MAX_PDF_BYTES", d.max_pdf_bytes),
        max_pdf_pages=whole("COLLECT_MAX_PDF_PAGES", d.max_pdf_pages),
        max_source_chars=whole("COLLECT_MAX_SOURCE_CHARS", d.max_source_chars),
        min_delay_seconds=_number(
            env, "COLLECT_MIN_DELAY_SECONDS", d.min_delay_seconds, whole=False
        ),
        retries=whole("COLLECT_RETRIES", d.retries),
        backoff_seconds=_number(env, "COLLECT_BACKOFF_SECONDS", d.backoff_seconds, whole=False),
        max_sitemaps=whole("COLLECT_MAX_SITEMAPS", d.max_sitemaps),
        max_sitemap_urls=whole("COLLECT_MAX_SITEMAP_URLS", d.max_sitemap_urls),
        max_sitemap_bytes=whole("COLLECT_MAX_SITEMAP_BYTES", d.max_sitemap_bytes),
        max_attempts=whole("COLLECT_MAX_ATTEMPTS", d.max_attempts),
        max_retrieval_urls=whole("COLLECT_MAX_RETRIEVAL_URLS", d.max_retrieval_urls),
        max_requests=whole("COLLECT_MAX_REQUESTS", d.max_requests),
        max_domains=whole("COLLECT_MAX_DOMAINS", d.max_domains),
        max_linked_pdfs=whole("COLLECT_MAX_LINKED_PDFS", d.max_linked_pdfs),
        reserved_independent=whole("COLLECT_RESERVED_INDEPENDENT", d.reserved_independent),
        retrieval_focuses=_focuses(env, d.retrieval_focuses),
        retrieval_concurrency=_concurrency(env, d.retrieval_concurrency),
        low_value_hosts=_host_list(env, "COLLECT_LOW_VALUE_HOSTS", d.low_value_hosts),
        never_contact_hosts=_host_list(env, "COLLECT_NEVER_CONTACT_HOSTS", d.never_contact_hosts),
        gap_search_urls=whole("COLLECT_GAP_SEARCH_URLS", d.gap_search_urls),
        gap_search_reserve_eur=_euros(
            env, "COLLECT_GAP_SEARCH_RESERVE_EUR", d.gap_search_reserve_eur
        ),
    )
