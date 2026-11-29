"""#229 fix round (owner decision, 29 Nov 2026): for an entity without a website, the collection
crawls its group's website. Every page of it, and every PDF linked from one of its pages wherever
hosted, is the group's own claim: `supplier_claim` with the group-level label ("Group level:
<group>", #195), never `third_party` and never the entity's own claim, even when it names the
entity. Sources off the group's website, and the entity-with-a-website case, are unchanged."""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Engine

from app.assessment.rules import FactView
from app.assessment.stage import collected_documents
from app.extraction.grounding import fold, normalise
from app.extraction.settings import ExtractionSettings
from app.extraction.source_type import classify_source, host_of
from app.extraction.stage import SourceText, Supplier, Tally, judge
from app.llm_schemas import FieldExtraction
from app.profile_definition import FieldDefinition
from tests.extraction.support import Asked, add_source, facts_of, item, not_found, scripted
from tests.extraction.test_stage import run_stage, setup

ENTITY = "Amcor Flexibles Sarrebourg SAS"
GROUP = "Amcor"
GROUP_SITE = "https://www.amcor.com/"
GROUP_PAGE_URL = "https://www.amcor.com/locations/sarrebourg"
LINKING_PAGE_URL = "https://www.amcor.com/investors"
PDF_URL = "https://cdn.files-example.net/amcor/sarrebourg-report.pdf"
PRESS_URL = "https://www.news.example/sarrebourg"
ENTITY_TEXT = "Amcor Flexibles Sarrebourg SAS employs 400 people in Sarrebourg."
ENTITY_QUOTE = "Amcor Flexibles Sarrebourg SAS employs 400 people"
GROUP_IDENTITY: dict[str, Any] = {
    "legal_name": ENTITY,
    "website": None,
    "group_name": GROUP,
    "group_website": GROUP_SITE,
}


def respond_on(source_id: uuid.UUID | None = None) -> Any:
    """The employee count from `ENTITY_QUOTE`, on the given source only (any when None)."""

    def respond(asked: Asked) -> list[dict[str, Any]]:
        wanted = source_id is None or asked.source_id == str(source_id)
        return [
            item(name, "400", ENTITY_QUOTE, asked.source_id)
            if name == "employee_count" and wanted
            else not_found(name)
            for name in asked.fields
        ]

    return respond


# --- (1) a page of the group's website that names the entity ---


def test_a_group_site_page_naming_the_entity_is_the_groups_claim(engine: Engine) -> None:
    organisation_id, run_id, _source = setup(engine, ENTITY_TEXT, GROUP_PAGE_URL, **GROUP_IDENTITY)

    run_stage(engine, organisation_id, run_id, scripted(respond_on()))

    fact = facts_of(engine, run_id)["employee_count"]
    assert fact.status == "proposed" and fact.quote == ENTITY_QUOTE
    assert fact.source_type == "supplier_claim"
    assert fact.group_level == GROUP


# --- (2) a PDF on another host linked from a page of the group's website ---


def test_a_pdf_on_another_host_linked_from_a_group_page_is_the_groups_claim(
    engine: Engine,
) -> None:
    organisation_id, run_id, page = setup(
        engine, "Amcor investor documents.", LINKING_PAGE_URL, **GROUP_IDENTITY
    )
    pdf = add_source(
        engine,
        organisation_id,
        run_id,
        PDF_URL,
        ENTITY_TEXT,
        content_type="application/pdf",
        linked_from=page,
    )

    run_stage(engine, organisation_id, run_id, scripted(respond_on(pdf)))

    fact = facts_of(engine, run_id)["employee_count"]
    assert fact.status == "proposed" and fact.source_url == PDF_URL
    assert fact.source_type == "supplier_claim"
    assert fact.group_level == GROUP


def test_the_group_site_and_its_linked_pdfs_are_typed_the_groups_claim() -> None:
    assert classify_source(GROUP_PAGE_URL, None, group_website=GROUP_SITE) == "supplier_claim"
    assert classify_source("https://investors.amcor.com/x", None, group_website=GROUP_SITE) == (
        "supplier_claim"
    )
    linked = classify_source(PDF_URL, None, (), LINKING_PAGE_URL, GROUP_SITE)
    assert linked == "supplier_claim"
    # the same PDF found elsewhere, or linked from a page off the group's website: third-party
    assert classify_source(PDF_URL, None, group_website=GROUP_SITE) == "third_party"
    assert classify_source(PDF_URL, None, (), PRESS_URL, GROUP_SITE) == "third_party"
    # a look-alike host is not the group's website
    assert classify_source("https://notamcor.com/a", None, group_website=GROUP_SITE) == (
        "third_party"
    )


# --- (3) a third-party page off the group's website stays third-party ---


def test_a_third_party_page_off_the_group_site_stays_third_party(engine: Engine) -> None:
    organisation_id, run_id, _source = setup(engine, ENTITY_TEXT, PRESS_URL, **GROUP_IDENTITY)

    run_stage(engine, organisation_id, run_id, scripted(respond_on()))

    fact = facts_of(engine, run_id)["employee_count"]
    assert fact.status == "proposed"
    assert fact.source_type == "third_party"
    assert fact.group_level is None


def test_an_entity_with_its_own_website_keeps_the_previous_typing_of_group_pages() -> None:
    # No group-website crawl for an entity with a website: unchanged (#195).
    own = "https://www.sarrebourg-flexibles.example/"
    supplier = Supplier(ENTITY, own, "FR", group_name=GROUP, group_website=GROUP_SITE)
    page = source(ENTITY_TEXT, GROUP_PAGE_URL, classify_source(GROUP_PAGE_URL, own))

    assert page.source_type == "third_party"
    assert not supplier.via_group_website(page)
    assert supplier.group_level(page) is None


# --- (4) a group-site fact never clears the financial-document gap ---

REVENUE = FieldDefinition(
    id="revenue",
    labels={"en": "Revenue"},
    kind="fact",
    extraction_hint="Annual revenue",
    certification=False,
    concerns_people=False,
    key_figure=False,
    header_detail=False,
    timeline=False,
)
REVENUE_TEXT = "Amcor Flexibles Sarrebourg SAS reported revenue of EUR 120 million in 2025."
REVENUE_QUOTE = "Amcor Flexibles Sarrebourg SAS reported revenue of EUR 120 million"
SUPPLIER = Supplier(ENTITY, None, "FR", group_name=GROUP, group_website=GROUP_SITE)


def source(text: str, url: str, source_type: str, linked_from_url: str | None = None) -> SourceText:
    return SourceText(
        id=uuid.uuid4(),
        url=url,
        fetched_at=datetime(2026, 11, 29, tzinfo=UTC),
        author=None,
        text=text,
        source_type=source_type,
        publisher=host_of(url) or url,
        normalised=normalise(text),
        folded=fold(text),
        linked_from_url=linked_from_url,
    )


def revenue_fact(url: str, linked_from_url: str | None = None) -> FactView:
    """The revenue fact as extraction keeps it from a source typed as `_load` types it."""
    given = source(
        REVENUE_TEXT,
        url,
        classify_source(url, None, (), linked_from_url, GROUP_SITE),
        linked_from_url,
    )
    answer = FieldExtraction(
        field="revenue",
        status="found",
        value="EUR 120 million",
        quote=REVENUE_QUOTE,
        source_id=str(given.id),
    )
    kept = judge(answer, given, Tally(), {"revenue": REVENUE}, ExtractionSettings(), SUPPLIER)
    assert kept is not None
    return FactView(
        "f",
        "revenue",
        "proposed",
        kept.value,
        kept.quote,
        False,
        kept.source.source_type,
        kept.group_level,
    )


def test_a_group_site_financial_fact_does_not_clear_the_financial_document_gap() -> None:
    page = revenue_fact(GROUP_PAGE_URL)
    pdf = revenue_fact(PDF_URL, LINKING_PAGE_URL)

    for fact in (page, pdf):
        assert fact.source_type == "supplier_claim" and fact.group_level == GROUP
    assert collected_documents([page]) == frozenset()
    assert collected_documents([pdf]) == frozenset()


def test_the_same_fact_from_a_third_party_page_still_clears_the_gap() -> None:
    fact = revenue_fact(PRESS_URL)

    assert fact.source_type == "third_party" and fact.group_level is None
    assert collected_documents([fact]) == frozenset({"income_statement"})
