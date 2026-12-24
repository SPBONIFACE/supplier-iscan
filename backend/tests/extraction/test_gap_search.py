"""The targeted search for empty fields (#191, spec F3). Fake providers and a mock site: no
network, no real key, no paid call."""

import logging
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit

import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from app.collection.limiter import slot_key
from app.collection.settings import CollectionSettings, load_collection_settings
from app.crawl import build_client
from app.extraction import gap_search as gap_module
from app.extraction.gap_search import MAX_REQUESTS, make_gap_search
from app.extraction.settings import ExtractionSettings
from app.extraction.stage import make_extraction_stage
from app.limits.budget import RunBudgetExhausted
from app.models import CrawlPermission, Fact, ProfileRun, Source
from app.profile_definition import load_profile_definition
from app.providers import Providers, RetrievedUrl
from app.providers.errors import ProviderCallError
from app.providers.fake import FakeRetrievalAdapter, fake_adapters
from app.redaction import RedactionGate, RedactionUnavailable
from app.runs.stages import RunStopped, StageContext
from tests.collection.support import CONTACT, HOST, OTHER, RESOLVER, html
from tests.extraction.support import (
    DEFINITION,
    PROMPTS,
    Asked,
    Scripted,
    add_source,
    context_for,
    facts_of,
    item,
    run_row,
    scripted,
    set_identity,
)
from tests.factories import create_organisation
from tests.http_client.support import PUBLIC_V4, MockSite
from tests.providers.support import SENTINEL_KEY, catalogue, config, make_meter
from tests.runs_support import create_run

WEBSITE = f"https://{HOST}"
HOME = f"https://{HOST}/"
PLANTS = f"https://{OTHER}/plants"
HOME_TEXT = "Acme Supplies SA makes packaging for food brands."
PLANTS_QUOTE = "Acme Supplies SA operates production sites in Sarrebourg, France and Leeds"
PLANTS_TEXT = f"<p>{PLANTS_QUOTE}.</p>"
GAP_FIELDS = ["production_sites", "quality_management", "environmental_management"]
LIMITS = CollectionSettings(min_delay_seconds=0, backoff_seconds=0, retries=0)
EXTRACT = ExtractionSettings(max_input_chars=20_000, groups_per_call=0, extract_concurrency=1)
LOGGER = "app.extraction.gap_search"


class Budget:
    """A budget gate that refuses every attempt once `allowed` attempts were made."""

    def __init__(self, allowed: int) -> None:
        self.allowed = allowed
        self.checks = 0

    @property
    def max_retries(self) -> int:
        return 0

    def check(self, organisation_id: uuid.UUID, run_id: uuid.UUID, estimate: Decimal) -> None:
        self.checks += 1
        if self.checks > self.allowed:
            raise RunBudgetExhausted


def providers(
    structuring: Scripted, retrieval: FakeRetrievalAdapter, budget: Budget | None = None
) -> Providers:
    cat = catalogue(config("primary"))
    return Providers(
        cat,
        {"GEMINI_API_KEY": SENTINEL_KEY},
        fake_adapters(cat, structuring=structuring, retrieval=retrieval),
        meter=make_meter(None),
        budget=budget,
    )


def start(engine: Engine, **identity: Any) -> tuple[uuid.UUID, uuid.UUID]:
    organisation_id = create_organisation(engine)
    run_id = create_run(engine, organisation_id, stage="extraction", status="running")
    set_identity(engine, run_id, website=identity.pop("website", WEBSITE), **identity)
    add_source(engine, organisation_id, run_id, HOME, HOME_TEXT)
    return organisation_id, run_id


def answer_plants(asked: Asked) -> list[dict[str, Any]]:
    """The base sources give nothing; the plants page gives the production sites."""
    if "Sarrebourg" in asked.text and "production_sites" in asked.fields:
        return [
            item("production_sites", "Sarrebourg, France; Leeds", PLANTS_QUOTE, asked.source_id)
        ]
    return []


def search_with(
    site: MockSite,
    collection: CollectionSettings = LIMITS,
    budget_eur: Decimal | None = Decimal("1.50"),
) -> Any:
    return make_gap_search(
        DEFINITION,
        PROMPTS,
        budget_eur,
        CONTACT,
        collection,
        EXTRACT,
        client_factory=lambda **kw: build_client(
            CONTACT, resolver=RESOLVER, inner_transport=site.transport, **kw
        ),
    )


def run_stage(
    engine: Engine,
    organisation_id: uuid.UUID,
    run_id: uuid.UUID,
    provider_set: Providers | None,
    site: MockSite,
    collection: CollectionSettings = LIMITS,
    check_stop: Any = lambda: None,
) -> Any:
    stage = make_extraction_stage(
        DEFINITION, PROMPTS, EXTRACT, gap_search=search_with(site, collection)
    )
    context = StageContext(
        run_id,
        organisation_id,
        "extraction",
        context_for(engine, organisation_id, run_id, provider_set).database,
        provider_set,
        check_stop,
    )
    return stage(context)


def requested(site: MockSite) -> list[str]:
    return [f"https://{s.host_header}{urlsplit(s.url).path}" for s in site.seen]


def sources(engine: Engine, run_id: uuid.UUID) -> list[str]:
    with Session(engine) as db:
        return sorted(db.scalars(select(Source.url).where(Source.run_id == run_id)))


def gap_log(caplog: pytest.LogCaptureFixture) -> str:
    lines = [r.getMessage() for r in caplog.records if r.name == LOGGER]
    assert len(lines) == 1, lines
    return lines[0]


# -- what it fills ------------------------------------------------------------------------------


def test_an_empty_gap_field_is_filled_from_a_new_source(
    engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER)
    organisation_id, run_id = start(engine, country="FR")
    structuring = scripted(answer_plants)
    retrieval = FakeRetrievalAdapter([[RetrievedUrl(url=PLANTS, snippet="Acme plants")]])
    site = MockSite({(OTHER, "/plants"): html(PLANTS_TEXT)})

    assert (
        run_stage(engine, organisation_id, run_id, providers(structuring, retrieval), site) is None
    )

    facts = facts_of(engine, run_id)
    plants = facts["production_sites"]
    assert plants.status == "proposed" and plants.value == "Sarrebourg, France; Leeds"
    assert plants.quote == PLANTS_QUOTE and plants.source_url == PLANTS
    assert plants.source_type == "third_party" and plants.fetched_at is not None
    # One fact per field: a value replaces the not_found fact, it never adds a second one.
    with Session(engine) as db:
        assert len(list(db.scalars(select(Fact).where(Fact.run_id == run_id)))) == len(facts)
    # The other searched fields still read "No public evidence found".
    assert facts["quality_management"].status == "not_found"
    assert facts["environmental_management"].status == "not_found"
    # Its new source is a source of the run like any other.
    assert sources(engine, run_id) == sorted([HOME, PLANTS])
    assert run_row(engine, run_id).gap_search_at is not None
    # ONE retrieval request: the supplier lines and one line naming the empty gap fields.
    (call,) = retrieval.calls
    query = call.query.text
    assert "Acme Supplies SA" in query and WEBSITE in query and "FR" in query
    plants_hint = next(f for f in DEFINITION.fields() if f.id == "production_sites").extraction_hint
    assert f"Production sites ({plants_hint.rstrip('.')})" in query
    assert "Quality management certification" in query
    assert "Environmental management certification" in query
    assert "Field groups lacking evidence" not in query
    # Only the empty gap fields are asked, and only of the new source.
    gap_calls = [a for a in structuring.asked if "Sarrebourg" in a.text]
    assert len(gap_calls) == 1 and sorted(gap_calls[0].fields) == sorted(GAP_FIELDS)
    assert all(HOME_TEXT not in a.text for a in gap_calls)
    line = gap_log(caplog)
    assert line.endswith("3 fields searched, 1 addresses read, 1 facts found, outcome=completed")
    assert OTHER not in line and "Acme" not in line and "Sarrebourg" not in line
    with engine.connect() as connection:  # its requests held the shared slot of the domain (#96)
        assert set(connection.scalars(text("SELECT domain_hash FROM crawl_slots"))) == {
            slot_key(OTHER)
        }


def test_a_list_field_keeps_several_entries_from_the_search(
    engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    """#230: the first entry replaces the not_found fact, the others are added as #2, #3, ...;
    a value naming a site already kept is merged, as in the extraction."""
    caplog.set_level(logging.INFO, logger=LOGGER)
    organisation_id, run_id = start(engine)

    def respond(asked: Asked) -> list[dict[str, Any]]:
        if "Sarrebourg" not in asked.text or "production_sites" not in asked.fields:
            return []
        return [
            item("production_sites", "Sarrebourg, France", PLANTS_QUOTE, asked.source_id),
            item("production_sites", "Leeds", PLANTS_QUOTE, asked.source_id),
            item("production_sites", "sarrebourg", PLANTS_QUOTE, asked.source_id),
        ]

    structuring = scripted(respond)
    retrieval = FakeRetrievalAdapter([[RetrievedUrl(url=PLANTS)]])
    site = MockSite({(OTHER, "/plants"): html(PLANTS_TEXT)})

    run_stage(engine, organisation_id, run_id, providers(structuring, retrieval), site)

    with Session(engine) as db:
        rows = list(db.scalars(select(Fact).where(Fact.run_id == run_id)))
    plants = sorted(
        (f.field, f.value, f.status, f.source_url, f.section)
        for f in rows
        if f.field.startswith("production_sites")
    )
    assert plants == [
        ("production_sites", "Sarrebourg, France", "proposed", PLANTS, "production_footprint"),
        ("production_sites#2", "Leeds", "proposed", PLANTS, "production_footprint"),
    ]
    assert gap_log(caplog).endswith("2 facts found, outcome=completed")


def test_a_list_field_with_an_entry_is_not_searched(engine: Engine) -> None:
    organisation_id, run_id = start(engine)
    plant_quote = "Acme Supplies SA runs its plant in Lyon, France"
    add_source(engine, organisation_id, run_id, f"https://{HOST}/plants", f"{plant_quote}.")

    def respond(asked: Asked) -> list[dict[str, Any]]:
        if "Lyon" in asked.text and "production_sites" in asked.fields:
            return [item("production_sites", "Lyon, France", plant_quote, asked.source_id)]
        return []

    structuring = scripted(respond)
    retrieval = FakeRetrievalAdapter([[RetrievedUrl(url=PLANTS)]])
    site = MockSite({(OTHER, "/plants"): html(PLANTS_TEXT)})

    run_stage(engine, organisation_id, run_id, providers(structuring, retrieval), site)

    assert "Production sites" not in retrieval.calls[0].query.text
    gap_call = next(a for a in structuring.asked if "Sarrebourg" in a.text)
    assert "production_sites" not in gap_call.fields


def test_a_fact_found_before_is_never_changed_nor_asked_again(engine: Engine) -> None:
    organisation_id, run_id = start(engine)
    home_quote = "Acme Supplies SA is certified ISO 9001:2015"
    add_source(engine, organisation_id, run_id, f"https://{HOST}/quality", f"{home_quote}.")

    def respond(asked: Asked) -> list[dict[str, Any]]:
        if "ISO 9001:2015" in asked.text:
            return [item("quality_management", "ISO 9001:2015", home_quote, asked.source_id)]
        if "Sarrebourg" in asked.text:
            # The gap answer also offers a value for the field found before: never taken.
            return [
                item("production_sites", "Sarrebourg", PLANTS_QUOTE, asked.source_id),
                item("quality_management", "ISO 14001", PLANTS_QUOTE, asked.source_id),
            ]
        return []

    structuring = scripted(respond)
    retrieval = FakeRetrievalAdapter([[RetrievedUrl(url=PLANTS)]])
    site = MockSite({(OTHER, "/plants"): html(PLANTS_TEXT)})

    run_stage(engine, organisation_id, run_id, providers(structuring, retrieval), site)

    facts = facts_of(engine, run_id)
    assert facts["quality_management"].value == "ISO 9001:2015"
    assert facts["production_sites"].value == "Sarrebourg"
    gap_call = next(a for a in structuring.asked if "Sarrebourg" in a.text)
    assert "quality_management" not in gap_call.fields
    assert "Quality management certification" not in retrieval.calls[0].query.text


def test_every_extraction_rule_applies_and_a_discarded_value_is_counted(engine: Engine) -> None:
    organisation_id, run_id = start(engine)

    def respond(asked: Asked) -> list[dict[str, Any]]:
        if "Sarrebourg" not in asked.text:
            return []
        return [
            # Not verbatim in the source: discarded and counted as a grounding failure.
            item("environmental_management", "ISO 14001", "certified ISO 14001", asked.source_id),
            # A field that was not asked: an invalid item.
            item("employee_count", "240", PLANTS_QUOTE, asked.source_id),
        ]

    before = run_row(engine, run_id)
    structuring = scripted(respond)
    retrieval = FakeRetrievalAdapter([[RetrievedUrl(url=PLANTS)]])
    site = MockSite({(OTHER, "/plants"): html(PLANTS_TEXT)})

    run_stage(engine, organisation_id, run_id, providers(structuring, retrieval), site)

    facts = facts_of(engine, run_id)
    assert facts["environmental_management"].status == "not_found"
    assert facts["employee_count"].status == "not_found"
    run = run_row(engine, run_id)
    assert run.grounding_failures == before.grounding_failures + 1
    assert run.invalid_items >= before.invalid_items + 1


# -- when it runs -------------------------------------------------------------------------------


def _no_call_retrieval() -> FakeRetrievalAdapter:
    return FakeRetrievalAdapter([])  # any request fails the test


def test_no_request_when_no_gap_field_is_empty(engine: Engine) -> None:
    organisation_id, run_id = start(engine)
    text = (
        "Acme Supplies SA operates production sites in Sarrebourg. Acme Supplies SA is "
        "certified ISO 9001. Acme Supplies SA is certified ISO 14001."
    )
    add_source(engine, organisation_id, run_id, f"https://{HOST}/about", text)

    def respond(asked: Asked) -> list[dict[str, Any]]:
        if "ISO 14001" not in asked.text:
            return []
        return [
            item("production_sites", "Sarrebourg", "operates production sites in Sarrebourg",
                 asked.source_id),
            item("quality_management", "ISO 9001", "Acme Supplies SA is certified ISO 9001",
                 asked.source_id),
            item("environmental_management", "ISO 14001",
                 "Acme Supplies SA is certified ISO 14001", asked.source_id),
        ]  # fmt: skip

    site = MockSite({})
    run_stage(
        engine, organisation_id, run_id, providers(scripted(respond), _no_call_retrieval()), site
    )

    assert site.seen == [] and run_row(engine, run_id).gap_search_at is None


def _with_empty_facts(engine: Engine, organisation_id: uuid.UUID, run_id: uuid.UUID) -> None:
    """The base extraction stored every fact field, all `not_found`."""
    with Session(engine) as db:
        for section in DEFINITION.sections:
            for field in section.fields:
                if field.kind == "fact":
                    db.add(
                        Fact(
                            run_id=run_id,
                            organisation_id=organisation_id,
                            section=section.id,
                            field=field.id,
                            status="not_found",
                        )
                    )
        db.commit()


def _search_only(
    engine: Engine,
    organisation_id: uuid.UUID,
    run_id: uuid.UUID,
    provider_set: Providers | None,
    site: MockSite,
    collection: CollectionSettings = LIMITS,
    budget_eur: Decimal | None = Decimal("1.50"),
) -> None:
    context = context_for(engine, organisation_id, run_id, provider_set)
    search_with(site, collection, budget_eur)(context)


def test_no_request_without_providers(engine: Engine, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER)
    organisation_id, run_id = start(engine)
    _with_empty_facts(engine, organisation_id, run_id)
    site = MockSite({})

    _search_only(engine, organisation_id, run_id, None, site)

    assert site.seen == [] and run_row(engine, run_id).gap_search_at is None
    assert gap_log(caplog).endswith("not made: no providers")


def test_no_request_for_a_natural_person_without_a_website(engine: Engine) -> None:
    organisation_id, run_id = start(
        engine, website=None, natural_person=True, legal_name="Zoe Brandstetter"
    )
    _with_empty_facts(engine, organisation_id, run_id)
    retrieval = _no_call_retrieval()
    site = MockSite({})

    _search_only(
        engine, organisation_id, run_id, providers(scripted(answer_plants), retrieval), site
    )

    assert retrieval.calls == [] and site.seen == []
    assert run_row(engine, run_id).gap_search_at is None


def test_no_request_when_disabled(engine: Engine) -> None:
    organisation_id, run_id = start(engine)
    _with_empty_facts(engine, organisation_id, run_id)
    retrieval = _no_call_retrieval()

    _search_only(
        engine,
        organisation_id,
        run_id,
        providers(scripted(answer_plants), retrieval),
        MockSite({}),
        CollectionSettings(min_delay_seconds=0, backoff_seconds=0, gap_search_urls=0),
    )

    assert retrieval.calls == [] and run_row(engine, run_id).gap_search_at is None


def test_no_request_when_the_spend_leaves_less_than_the_reserve(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    organisation_id, run_id = start(engine)
    _with_empty_facts(engine, organisation_id, run_id)
    retrieval = _no_call_retrieval()
    monkeypatch.setattr(gap_module, "spent", lambda *_a: Decimal("1.01"))

    _search_only(
        engine, organisation_id, run_id, providers(scripted(answer_plants), retrieval), MockSite({})
    )

    assert retrieval.calls == [] and run_row(engine, run_id).gap_search_at is None


def test_the_search_runs_at_exactly_the_reserve(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    organisation_id, run_id = start(engine)
    _with_empty_facts(engine, organisation_id, run_id)
    retrieval = FakeRetrievalAdapter([[]])
    monkeypatch.setattr(gap_module, "spent", lambda *_a: Decimal("1.00"))

    _search_only(
        engine, organisation_id, run_id, providers(scripted(answer_plants), retrieval), MockSite({})
    )

    assert len(retrieval.calls) == 1


def test_a_resumed_or_re_executed_stage_never_sends_it_twice(engine: Engine) -> None:
    organisation_id, run_id = start(engine)
    retrieval = FakeRetrievalAdapter([[RetrievedUrl(url=PLANTS)]])  # one answer only
    site = MockSite({(OTHER, "/plants"): html("<p>Acme Supplies SA news</p>")})
    provider_set = providers(scripted(lambda _a: []), retrieval)

    run_stage(engine, organisation_id, run_id, provider_set, site)
    made = run_row(engine, run_id).gap_search_at
    run_stage(engine, organisation_id, run_id, provider_set, site)

    assert len(retrieval.calls) == 1 and run_row(engine, run_id).gap_search_at == made


def test_the_settings_and_their_defaults() -> None:
    assert CollectionSettings().gap_search_urls == 3
    assert CollectionSettings().gap_search_reserve_eur == Decimal("0.50")
    loaded = load_collection_settings(
        {"COLLECT_GAP_SEARCH_URLS": "0", "COLLECT_GAP_SEARCH_RESERVE_EUR": "0.75"}
    )
    assert loaded.gap_search_urls == 0 and loaded.gap_search_reserve_eur == Decimal("0.75")
    flagged = [f.id for f in load_profile_definition().fields() if f.gap_search]
    assert flagged == GAP_FIELDS


# -- what it reads ------------------------------------------------------------------------------


def test_refusing_domains_are_excluded_and_a_stored_address_is_not_requested(
    engine: Engine,
) -> None:
    organisation_id, run_id = start(engine)
    with Session(engine) as db:
        for domain, decision in (("blocked.example", "blocked"), ("reserved.example", "excluded")):
            db.add(
                CrawlPermission(
                    run_id=run_id,
                    organisation_id=organisation_id,
                    domain=domain,
                    robots_result="found",
                    decision=decision,
                    checked_at=datetime(2026, 11, 29, tzinfo=UTC),
                )
            )
        db.commit()
    retrieval = FakeRetrievalAdapter(
        [
            [
                RetrievedUrl(url=HOME),  # already stored in the run
                RetrievedUrl(url="https://blocked.example/p"),
                RetrievedUrl(url=PLANTS),
            ]
        ]
    )
    site = MockSite({(OTHER, "/plants"): html(PLANTS_TEXT)})

    run_stage(engine, organisation_id, run_id, providers(scripted(answer_plants), retrieval), site)

    query = retrieval.calls[0].query.text
    assert "blocked.example" in query and "reserved.example" in query
    assert "linkedin.com" in query  # COLLECT_NEVER_CONTACT_HOSTS
    assert HOME not in requested(site) and not any("blocked" in u for u in requested(site))
    assert PLANTS in requested(site)


def test_at_most_the_configured_addresses_and_no_linked_pdf(engine: Engine) -> None:
    organisation_id, run_id = start(engine)
    pages = {
        (OTHER, f"/p{i}"): html(f"<p>Acme Supplies SA page {i}</p><a href='/r{i}.pdf'>report</a>")
        for i in range(5)
    }
    retrieval = FakeRetrievalAdapter(
        [[RetrievedUrl(url=f"https://{OTHER}/p{i}") for i in range(5)]]
    )
    site = MockSite(pages)

    run_stage(engine, organisation_id, run_id, providers(scripted(lambda _a: []), retrieval), site)

    pages_read = [u for u in requested(site) if urlsplit(u).path.startswith("/p")]
    assert pages_read == [f"https://{OTHER}/p0", f"https://{OTHER}/p1", f"https://{OTHER}/p2"]
    assert not any(u.endswith(".pdf") for u in requested(site))


def test_a_page_identical_to_a_stored_source_is_not_stored(
    engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER)
    organisation_id, run_id = start(engine)
    retrieval = FakeRetrievalAdapter([[RetrievedUrl(url=f"https://{OTHER}/copy")]])
    # The same text as the stored home page, whitespace aside.
    site = MockSite({(OTHER, "/copy"): html(f"<p>{HOME_TEXT.replace(' ', '   ')}</p>")})
    structuring = scripted(lambda _a: [])

    run_stage(engine, organisation_id, run_id, providers(structuring, retrieval), site)

    assert sources(engine, run_id) == [HOME]
    assert gap_log(caplog).endswith("0 facts found, outcome=no_usable_address")


def test_at_most_twenty_requests(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    organisation_id, run_id = start(engine)
    hosts = [f"press{i}.example" for i in range(10)]
    for host in hosts:
        monkeypatch.setitem(RESOLVER.answers, host, [PUBLIC_V4])
    pages = {(h, "/a"): html(f"<p>Acme Supplies SA on {h}</p>") for h in hosts}
    retrieval = FakeRetrievalAdapter([[RetrievedUrl(url=f"https://{h}/a") for h in hosts]])
    site = MockSite(pages)
    collection = CollectionSettings(min_delay_seconds=0, backoff_seconds=0, gap_search_urls=10)

    run_stage(
        engine, organisation_id, run_id, providers(scripted(lambda _a: []), retrieval), site,
        collection,
    )  # fmt: skip

    assert 0 < len(site.seen) <= MAX_REQUESTS


def test_the_runs_domains_count_against_the_domain_cap(engine: Engine) -> None:
    organisation_id, run_id = start(engine)
    with Session(engine) as db:
        for domain in ("acme.example", "one.example", "two.example"):
            db.add(
                CrawlPermission(
                    run_id=run_id,
                    organisation_id=organisation_id,
                    domain=domain,
                    robots_result="missing",
                    decision="allowed",
                    checked_at=datetime(2026, 11, 29, tzinfo=UTC),
                )
            )
        db.commit()
    retrieval = FakeRetrievalAdapter([[RetrievedUrl(url=PLANTS)]])
    site = MockSite({(OTHER, "/plants"): html(PLANTS_TEXT)})
    collection = CollectionSettings(min_delay_seconds=0, backoff_seconds=0, max_domains=3)

    run_stage(
        engine, organisation_id, run_id, providers(scripted(answer_plants), retrieval), site,
        collection,
    )  # fmt: skip

    assert site.seen == []  # a fourth domain is refused
    assert facts_of(engine, run_id)["production_sites"].status == "not_found"


# -- failure and cost ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (ProviderCallError(provider="google", config_id="primary", kind="unavailable"),
         "retrieval_failed"),
        (ProviderCallError(provider="google", config_id="primary", kind="invalid_response"),
         "retrieval_failed"),
        (None, "budget_exhausted"),  # the budget gate refuses the retrieval request
    ],
)  # fmt: skip
def test_a_retrieval_failure_ends_the_search_and_the_run_goes_on(
    engine: Engine, caplog: pytest.LogCaptureFixture, error: Exception | None, outcome: str
) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER)
    organisation_id, run_id = start(engine)
    site = MockSite({})
    retrieval = FakeRetrievalAdapter([error] if error else [])
    # The base extraction makes one call; with no error scripted, the gate refuses the next one.
    budget = None if error else Budget(allowed=1)

    result = run_stage(
        engine,
        organisation_id,
        run_id,
        providers(scripted(lambda _a: []), retrieval, budget),
        site,
    )

    assert result is None and site.seen == []
    assert all(f.status == "not_found" for f in facts_of(engine, run_id).values())
    assert gap_log(caplog).endswith(f"0 facts found, outcome={outcome}")
    if error is None:
        assert retrieval.calls == []  # the call was not made


def test_a_structuring_failure_ends_the_search_and_the_run_goes_on(
    engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER)
    organisation_id, run_id = start(engine)

    def respond(asked: Asked) -> Any:
        if "Sarrebourg" in asked.text:
            return ProviderCallError(provider="google", config_id="primary", kind="unavailable")
        return []

    retrieval = FakeRetrievalAdapter([[RetrievedUrl(url=PLANTS)]])
    site = MockSite({(OTHER, "/plants"): html(PLANTS_TEXT)})

    result = run_stage(
        engine, organisation_id, run_id, providers(scripted(respond), retrieval), site
    )

    assert result is None
    assert facts_of(engine, run_id)["production_sites"].status == "not_found"
    assert gap_log(caplog).endswith("1 addresses read, 0 facts found, outcome=structuring_failed")


def test_the_budget_gate_ends_the_search_and_the_run_never_spends_above_it(
    engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER)
    organisation_id, run_id = start(engine)
    structuring = scripted(answer_plants)
    retrieval = FakeRetrievalAdapter([[RetrievedUrl(url=PLANTS)]])
    site = MockSite({(OTHER, "/plants"): html(PLANTS_TEXT)})
    # The base extraction (one call) and the retrieval request pass; the gap extraction does not.
    budget = Budget(allowed=2)

    result = run_stage(
        engine, organisation_id, run_id, providers(structuring, retrieval, budget), site
    )

    assert result is None
    assert not any("Sarrebourg" in a.text for a in structuring.asked)  # the call was not made
    assert facts_of(engine, run_id)["production_sites"].status == "not_found"
    assert gap_log(caplog).endswith("0 facts found, outcome=budget_exhausted")


def test_a_stop_request_stops_the_run(engine: Engine) -> None:
    organisation_id, run_id = start(engine)
    retrieval = FakeRetrievalAdapter([[RetrievedUrl(url=PLANTS)]])
    site = MockSite({(OTHER, "/plants"): html(PLANTS_TEXT)})
    calls = [0]

    def check_stop() -> None:
        calls[0] += 1
        if run_row(engine, run_id).gap_search_at is not None:
            raise RunStopped

    with pytest.raises(RunStopped):
        run_stage(
            engine,
            organisation_id,
            run_id,
            providers(scripted(answer_plants), retrieval),
            site,
            check_stop=check_stop,
        )
    assert retrieval.calls == [] and site.seen == []


def test_the_query_passes_the_full_redaction_gate_and_fails_closed(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    organisation_id, run_id = start(engine)
    _with_empty_facts(engine, organisation_id, run_id)
    retrieval = FakeRetrievalAdapter([[]])

    class Failing(RedactionGate):
        def redact(self, text: str, **_: Any) -> Any:
            raise RedactionUnavailable

    monkeypatch.setattr(gap_module, "gate_for", lambda _db: Failing(lambda: ()))

    with pytest.raises(RedactionUnavailable):
        _search_only(
            engine, organisation_id, run_id, providers(scripted(answer_plants), retrieval),
            MockSite({}),
        )  # fmt: skip
    assert retrieval.calls == []  # nothing was sent
    # Not recorded as made: the resumed stage may make it.
    assert run_row(engine, run_id).gap_search_at is None


def test_a_redaction_failure_after_the_request_keeps_it_recorded(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    organisation_id, run_id = start(engine)
    _with_empty_facts(engine, organisation_id, run_id)
    retrieval = FakeRetrievalAdapter([[RetrievedUrl(url=PLANTS)]])
    site = MockSite({(OTHER, "/plants"): html(PLANTS_TEXT)})

    def failing_store(*_args: Any, **_kwargs: Any) -> Any:
        raise RedactionUnavailable  # the redaction before storage of the fetched page

    monkeypatch.setattr(gap_module, "store_source", failing_store)

    with pytest.raises(RedactionUnavailable):
        _search_only(
            engine, organisation_id, run_id, providers(scripted(answer_plants), retrieval), site
        )
    assert len(retrieval.calls) == 1
    # The request was sent: a resumed stage never sends it again.
    assert run_row(engine, run_id).gap_search_at is not None


def test_a_natural_persons_name_is_redacted_from_the_query(engine: Engine) -> None:
    organisation_id, run_id = start(
        engine,
        natural_person=True,
        legal_name="Zoe Brandstetter",
        registered_address="12 Rue des Lilas, 69003 Lyon",
    )
    _with_empty_facts(engine, organisation_id, run_id)
    retrieval = FakeRetrievalAdapter([[]])

    _search_only(
        engine, organisation_id, run_id, providers(scripted(answer_plants), retrieval), MockSite({})
    )

    (call,) = retrieval.calls
    assert "Brandstetter" not in call.query.text and "Lilas" not in call.query.text


def test_the_column_is_not_exposed() -> None:
    from pathlib import Path

    contract = Path(__file__).resolve().parents[3] / "openapi.yaml"
    assert "gap_search" not in contract.read_text(encoding="utf-8")
    assert "gap_search_at" in ProfileRun.__table__.columns
