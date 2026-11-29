"""#191: a page or PDF whose text is identical (whitespace normalised) to a source already kept in
the run is not stored, and takes no retrieval or linked-PDF slot; its request still counts."""

import logging
from dataclasses import replace
from typing import Any
from urllib.parse import urlsplit

import httpx2
import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.collection.collector import same_text_key
from app.collection.settings import CollectionSettings
from app.collection.source_store import SourceRecord
from app.models import Source
from app.providers import RetrievedUrl
from app.providers.fake import FakeRetrievalAdapter
from app.runs.executor import execute_run
from tests.collection.support import HOST, OTHER, html, make_collector, pdf_bytes, pdf_response
from tests.collection.test_adaptive_stage import environment, make_stage, providers_with, start
from tests.http_client.support import MockSite

NAME = "Acme Supplies SA"
SITE = f"https://{HOST}/"
AUDIT = "Audit report of Acme Supplies SA plant Sarrebourg"
Pages = dict[tuple[str, str], httpx2.Response]


def settings(**values: Any) -> CollectionSettings:
    return replace(CollectionSettings(min_delay_seconds=0.0, backoff_seconds=0.0), **values)


def pdf(text: str) -> httpx2.Response:
    return pdf_response(pdf_bytes(text))


def requested(site: MockSite) -> list[str]:
    return [f"https://{s.host_header}{urlsplit(s.url).path}" for s in site.seen]


def urls(stored: list[SourceRecord]) -> list[str]:
    return [record.url for record in stored]


def test_five_addresses_of_the_same_pdf_store_one_source_and_the_sixth_is_read() -> None:
    addresses = [f"https://{OTHER}/copy{i}.pdf" for i in range(1, 6)]
    sixth = f"https://{OTHER}/other.pdf"
    pages: Pages = {(OTHER, urlsplit(a).path): pdf(AUDIT) for a in addresses}
    pages[(OTHER, "/other.pdf")] = pdf("Certificate ISO 9001 of Acme Supplies SA")
    # Two retrieval slots only: without the rule, the sixth address would never be read.
    collector, site, stored, _sleeps, _ = make_collector(pages, settings(max_retrieval_urls=2))

    result = collector.collect(None, NAME, lambda _lacking, _excluded: [*addresses, sixth])

    assert urls(stored) == [addresses[0], sixth]
    assert sixth in requested(site)
    assert collector.duplicates == 4
    # Every copy was requested: they count against the request and attempt ceilings.
    assert all(a in requested(site) for a in addresses)
    assert result.attempts == 6
    # A duplicate is not a failure: nothing in the failure log for it.
    assert not any(f.url in addresses for f in result.failures)


def test_texts_that_differ_only_by_whitespace_are_identical() -> None:
    first, second = f"https://{OTHER}/a", f"https://{OTHER}/b"
    pages: Pages = {
        (OTHER, "/a"): html("<p>Acme Supplies SA   operates a plant in Leeds</p>"),
        (OTHER, "/b"): html("<p>Acme Supplies SA</p>\n<p>operates   a plant in Leeds</p>"),
    }
    collector, _site, stored, _sleeps, _ = make_collector(pages, settings())

    collector.collect(None, NAME, lambda _lacking, _excluded: [first, second])

    assert urls(stored) == [first]
    assert collector.duplicates == 1
    assert same_text_key(" a\n\tb  c ") == "a b c"


def test_a_different_text_is_stored() -> None:
    first, second = f"https://{OTHER}/a.pdf", f"https://{OTHER}/b.pdf"
    pages: Pages = {(OTHER, "/a.pdf"): pdf(AUDIT), (OTHER, "/b.pdf"): pdf(AUDIT + " 2025")}
    collector, _site, stored, _sleeps, _ = make_collector(pages, settings())

    collector.collect(None, NAME, lambda _lacking, _excluded: [first, second])

    assert urls(stored) == [first, second] and collector.duplicates == 0


def test_a_linked_pdf_identical_to_a_kept_one_takes_no_linked_pdf_slot() -> None:
    links = "".join(f"<a href='/{n}.pdf'>{n}</a>" for n in ("p1", "p2", "p3"))
    pages: Pages = {
        (OTHER, "/entry"): html(f"<p>Register entry of Acme Supplies SA</p>{links}"),
        (OTHER, "/p1.pdf"): pdf(AUDIT),
        (OTHER, "/p2.pdf"): pdf(AUDIT),  # the same document under another address
        (OTHER, "/p3.pdf"): pdf("Annual accounts of Acme Supplies SA"),
    }
    collector, _site, stored, _sleeps, _ = make_collector(pages, settings(max_linked_pdfs=2))

    collector.collect(None, NAME, lambda _lacking, _excluded: [f"https://{OTHER}/entry"])

    assert [u for u in urls(stored) if u.endswith(".pdf")] == [
        f"https://{OTHER}/p1.pdf",
        f"https://{OTHER}/p3.pdf",
    ]
    assert collector.duplicates == 1


def test_a_website_pdf_identical_to_a_kept_one_takes_no_pdf_slot() -> None:
    links = "".join(f"<a href='/docs/{n}.pdf'>{n}</a>" for n in ("a", "b", "c"))
    pages: Pages = {
        (HOST, "/"): html(f"<p>Acme Supplies SA</p>{links}"),
        (HOST, "/docs/a.pdf"): pdf(AUDIT),
        (HOST, "/docs/b.pdf"): pdf(AUDIT),
        (HOST, "/docs/c.pdf"): pdf("Sustainability report of Acme Supplies SA"),
    }
    collector, _site, stored, _sleeps, _ = make_collector(pages, settings(max_pdfs=2))

    collector.collect(SITE, NAME)

    assert [u for u in urls(stored) if u.endswith(".pdf")] == [
        f"https://{HOST}/docs/a.pdf",
        f"https://{HOST}/docs/c.pdf",
    ]


def test_the_stage_log_line_gives_the_number_of_duplicates_and_no_address(
    engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app.collection.stage")
    _org, run_id = start(engine)
    copies = [f"https://{OTHER}/copy{i}.pdf" for i in range(3)]
    pages: Pages = {(HOST, "/"): html("<p>Acme Supplies SA</p>")}
    pages |= {(OTHER, urlsplit(a).path): pdf(AUDIT) for a in copies}
    adapter = FakeRetrievalAdapter([[RetrievedUrl(url=a) for a in copies], [], [], []])

    execute_run(environment(engine, make_stage(pages), providers_with(adapter)), run_id)

    (line,) = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Collected")]
    assert line.endswith("2 duplicates)")
    assert OTHER not in line and "copy" not in line
    with Session(engine) as db:
        stored = list(db.scalars(select(Source.url).where(Source.run_id == run_id)))
    assert sorted(stored) == sorted([f"https://{HOST}/", copies[0]])


def test_a_store_that_finds_the_redacted_text_identical_counts_a_duplicate() -> None:
    first, second = f"https://{OTHER}/a.pdf", f"https://{OTHER}/b.pdf"
    pages: Pages = {(OTHER, "/a.pdf"): pdf(AUDIT), (OTHER, "/b.pdf"): pdf("Another text")}
    collector, site, stored, _sleeps, _ = make_collector(pages, settings(max_retrieval_urls=1))
    collector._store = lambda record: False if record.url == first else stored.append(record)

    collector.collect(None, NAME, lambda _lacking, _excluded: [first, second])

    # Not stored, and no slot taken: the next address is read and stored.
    assert urls(stored) == [second] and collector.duplicates == 1
    assert second in requested(site)
