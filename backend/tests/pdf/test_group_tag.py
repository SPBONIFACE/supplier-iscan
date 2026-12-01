"""The card PDF shows no "Group" tag (#234): the approved mock-up 230-pdf-production-sites shows a
group-level fact with its "Group level: <name>" label only. The tag is on the supplier card page."""

import html as htmllib

from app.pdf.render import build_context, render_html
from app.runs.routes import FactOut
from tests.pdf.support import all_facts, card, fact

PLANTS = "production_sites"
SECTION = "production_footprint"
GROUP = "Aldermoor Group SE"


def with_group_facts() -> list[FactOut]:
    """Every fact of the card, the plants as an entity plant, a group plant and a sister plant."""
    plants = [
        fact(PLANTS, SECTION, value="Montclair-sur-Loire, France"),
        fact(
            PLANTS,
            SECTION,
            value="Hamburg-Harburg, Germany",
            group_level=GROUP,
            group_scope="group",
        ),
        fact(
            PLANTS,
            SECTION,
            value="Leeds, United Kingdom",
            group_level="Aldermoor UK Ltd",
            group_scope="other_entity",
        ),
    ]
    facts: list[FactOut] = []
    for item in all_facts():
        facts.extend(plants if item.field == PLANTS else [item])
    return facts


def test_the_english_pdf_keeps_the_group_level_label_and_shows_no_tag() -> None:
    page = htmllib.unescape(render_html(card("en", facts=with_group_facts())))

    assert "Group level: Aldermoor Group SE" in page
    assert "Group level: Aldermoor UK Ltd" in page
    assert 'class="scope"' not in page
    assert ">Group<" not in page
    assert '<div class="v">Hamburg-Harburg, Germany</div>' in page


def test_the_french_pdf_keeps_the_group_level_label_and_shows_no_tag() -> None:
    page = htmllib.unescape(render_html(card("fr", facts=with_group_facts())))

    assert "Niveau groupe : Aldermoor Group SE" in page  # narrow no-break space before ":"
    assert 'class="scope"' not in page
    assert ">Groupe<" not in page


def test_the_pdf_context_has_no_tag_for_a_group_fact() -> None:
    context = build_context(card("en", facts=with_group_facts()))

    section = next(s for s in context["sections"] if s["id"] == SECTION)
    group_plant = next(b for b in section["fields"] if b["value"] == "Hamburg-Harburg, Germany")
    assert group_plant["value"] == "Hamburg-Harburg, Germany"  # no tag in front of the value
    assert group_plant["group_label"] == "Group level: Aldermoor Group SE"
    assert "scope" not in group_plant
