"""The card PDF with a list field (#230, mock-up 230-pdf-production-sites): one fact row per entry,
the label on the first row only with the count in its hint line, the position for assistive
technology on the next rows, "Cites:" lines and the cover counts. No database, no WeasyPrint."""

import html as htmllib
from datetime import UTC, datetime
from typing import Any

from app.pdf.render import build_context, render_html
from app.runs.routes import FactOut
from tests.pdf.support import all_facts, assessment, card, fact, not_found, statement

PLANTS = "production_sites"
SECTION = "production_footprint"
SITES = ["Montclair-sur-Loire, France", "Penang, Malaysia", "Hamburg-Harburg, Germany"]


def with_plants(entries: list[FactOut]) -> list[FactOut]:
    facts: list[FactOut] = []
    for item in all_facts():
        if item.field == PLANTS:
            facts.extend(entries)
        else:
            facts.append(item)
    return facts


def three_plants() -> list[FactOut]:
    return [
        fact(PLANTS, SECTION, value=SITES[0]),
        fact(
            PLANTS,
            SECTION,
            value=SITES[1],
            status="approved",
            source_type="third_party",
            reviewed_by_email="member@example.org",
            reviewed_at=datetime(2026, 11, 12, 9, 0, tzinfo=UTC),
        ),
        fact(PLANTS, SECTION, value=SITES[2], group_level="Aldermoor Group SE"),
    ]


def plant_blocks(context: dict[str, Any]) -> list[dict[str, Any]]:
    section = next(s for s in context["sections"] if s["id"] == SECTION)
    return [b for b in section["fields"] if b["label"] == "Production sites"]


def test_three_entries_give_three_blocks_one_label_and_the_count() -> None:
    plants = three_plants()
    context = build_context(card("en", facts=with_plants(plants)))

    blocks = plant_blocks(context)
    assert [b["value"] for b in blocks] == SITES
    assert [b["count"] for b in blocks] == ["3 entries"] * 3
    assert [b["position"] for b in blocks] == [
        "",
        "Production sites, 2 of 3",
        "Production sites, 3 of 3",
    ]
    assert blocks[1]["byline"] == "Approved by member@example.org on Nov 12, 2026"
    assert blocks[2]["group_label"] == "Group level: Aldermoor Group SE"


def test_the_html_prints_the_label_once_with_the_count_in_the_hint() -> None:
    page = htmllib.unescape(render_html(card("en", facts=with_plants(three_plants()))))

    assert page.count('<div class="l">Production sites<span class="hint">3 entries</span>') == 1
    assert '<span class="vh">Production sites, 2 of 3</span>' in page
    assert '<span class="vh">Production sites, 3 of 3</span>' in page
    for site in SITES:
        assert f'<div class="v">{site}</div>' in page


def test_the_french_card_says_entrees_and_sur() -> None:
    page = htmllib.unescape(render_html(card("fr", facts=with_plants(three_plants()))))

    assert "3 entrées" in page
    assert "Sites de production, 2 sur 3" in page


def test_one_entry_and_no_entry_look_as_before() -> None:
    one = build_context(card("en", facts=with_plants([fact(PLANTS, SECTION, value=SITES[0])])))
    (block,) = plant_blocks(one)
    assert block["count"] == "" and block["position"] == "" and block["value"] == SITES[0]

    none = build_context(card("en", facts=with_plants([not_found(PLANTS, SECTION)])))
    (block,) = plant_blocks(none)
    assert block["state"] == "missing" and block["count"] == ""


def test_statements_citing_entries_two_and_three_show_the_field_label() -> None:
    plants = three_plants()
    facts = with_plants(plants)
    items = [
        statement("strength", "A plant in Asia.", cited_fact_ids=[plants[1].id]),
        statement("threat", "A group plant.", cited_fact_ids=[plants[2].id]),
    ]

    context = build_context(card("en", facts=facts, assessment=assessment(items)))

    assert [s["cites"] for s in context["groups"]["swot"]] == [
        ["Production sites"],
        ["Production sites"],
    ]


def test_the_cover_counts_entries_as_facts_and_an_empty_list_once() -> None:
    baseline = build_context(card("en", facts=all_facts()))
    listed = build_context(card("en", facts=with_plants(three_plants())))
    empty = build_context(card("en", facts=with_plants([not_found(PLANTS, SECTION)])))

    def numbers(context: dict[str, Any]) -> tuple[int, int]:
        summary = context["facts_summary"]  # "{total} facts · {proposed} ... · {missing} fields"
        parts = summary.split(" · ")
        return int(parts[0].split()[0]), int(parts[2].split()[0])

    base_total, base_missing = numbers(baseline)
    assert numbers(listed) == (base_total + 2, base_missing)  # three entries in place of one
    assert numbers(empty) == (base_total, base_missing + 1)  # counted once among the missing
