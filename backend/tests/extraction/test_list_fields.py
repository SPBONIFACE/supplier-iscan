"""List fields (#230): one fact per production site, no database change.

The helpers of `app.list_fields` (keys, site key, merge), the flag in the profile definition, the
line sent to the model, and what the extraction stage stores on both concurrency paths, with a fake
provider. Each sentence of the criterion "Extraction keeps one entry per site" has a test here.
"""

import json
import logging
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.config import ConfigurationError
from app.extraction.settings import ExtractionSettings
from app.extraction.stage import fields_text, make_extraction_stage
from app.limits.budget import RunBudgetExhausted
from app.list_fields import (
    LIST_MAX_ENTRIES,
    Merged,
    add_entry,
    base_field,
    entry_key,
    entry_number,
    grouped,
    site_key,
)
from app.models import Fact
from app.profile_definition import EXAMPLE_FILE, load_profile_definition
from tests.extraction.support import (
    DEFINITION,
    PROMPTS,
    Asked,
    add_source,
    context_for,
    item,
    not_found,
    providers_with,
    run_row,
    scripted,
    set_identity,
)
from tests.factories import create_organisation
from tests.runs_support import create_run

PLANTS = "production_sites"
STAGE_LOGGER = "app.extraction.stage"


# --- app.list_fields -----------------------------------------------------------------------------


def test_entry_keys_keep_the_plain_id_for_entry_one() -> None:
    assert entry_key(PLANTS, 1) == PLANTS
    assert entry_key(PLANTS, 2) == "production_sites#2"
    assert entry_key(PLANTS, 12) == "production_sites#12"
    with pytest.raises(ValueError):
        entry_key(PLANTS, 0)
    assert base_field("production_sites#12") == PLANTS and base_field(PLANTS) == PLANTS
    assert entry_number(PLANTS) == 1 and entry_number("production_sites#10") == 10


def test_entries_are_ordered_by_number_never_by_text() -> None:
    keys = [entry_key(PLANTS, n) for n in (10, 2, 1, 11, 9)] + ["founding_year"]
    groups = grouped(keys, lambda key: key)
    assert groups[PLANTS] == [entry_key(PLANTS, n) for n in (1, 2, 9, 10, 11)]
    assert groups["founding_year"] == ["founding_year"]


@pytest.mark.parametrize(
    ("value", "key"),
    [
        ("Newnan, GA", "newnan"),
        ("Newnan, Georgia (USA)", "newnan"),
        ("newnan", "newnan"),
        ("Saint-Étienne (FR)", "saint etienne"),
        ("  Bulle   Switzerland ", "bulle switzerland"),
        ("Hamburg-Harburg, Germany", "hamburg harburg"),
    ],
)
def test_the_site_key_ignores_case_accents_punctuation_and_what_follows_a_comma(
    value: str, key: str
) -> None:
    assert site_key(value) == key


def test_the_merge_drops_a_known_site_and_stops_at_the_cap() -> None:
    entries: list[str] = []
    assert add_entry(entries, "Newnan, Georgia (USA)", str) is Merged.KEPT
    assert add_entry(entries, "Newnan, GA", str) is Merged.DUPLICATE
    assert entries == ["Newnan, Georgia (USA)"]  # the first keeps its value
    for n in range(2, LIST_MAX_ENTRIES + 1):
        assert add_entry(entries, f"Site {n}", str) is Merged.KEPT
    assert add_entry(entries, "One more", str) is Merged.OVER_CAP
    assert add_entry(entries, "newnan", str) is Merged.DUPLICATE  # a duplicate, not over cap
    assert len(entries) == LIST_MAX_ENTRIES == 12


# --- the flag in the profile definition ----------------------------------------------------------


def test_the_example_definition_has_exactly_one_list_field() -> None:
    assert [f.id for f in DEFINITION.fields() if f.list] == [PLANTS]
    plants = next(f for f in DEFINITION.fields() if f.id == PLANTS)
    assert plants.extraction_hint == (
        "The production sites (city and country, or site name): one item per site named. "
        "A statement giving only a number of sites or only countries is one item."
    )


def _definition_with(tmp_path: Path, **flags: Any) -> Path:
    document = json.loads(EXAMPLE_FILE.read_text(encoding="utf-8"))
    for section in document["sections"]:
        for field in section["fields"]:
            field.pop("list", None)
            if field["id"] == "main_products":
                field.update(flags)
    path = tmp_path / "definition.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_a_definition_without_the_flag_loads_as_before(tmp_path: Path) -> None:
    definition = load_profile_definition(_definition_with(tmp_path))
    assert not any(f.list for f in definition.fields())


def test_a_definition_with_the_flag_on_a_field_loads(tmp_path: Path) -> None:
    definition = load_profile_definition(_definition_with(tmp_path, list=True))
    assert [f.id for f in definition.fields() if f.list] == ["main_products"]


def test_a_flag_that_is_not_a_boolean_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="list"):
        load_profile_definition(_definition_with(tmp_path, list="yes"))


# --- what is sent to the model --------------------------------------------------------------------


def test_a_list_field_is_marked_in_the_field_list() -> None:
    fields = {f.id: f for f in DEFINITION.fields()}
    text = fields_text([fields["founding_year"], fields[PLANTS]])
    lines = text.splitlines()
    assert lines[0] == f"- founding_year: {fields['founding_year'].extraction_hint}"
    mark = "- production_sites (list: one item per entry, at most 12): "
    assert lines[1] == mark + fields[PLANTS].extraction_hint


def test_the_prompt_set_tells_the_model_about_list_fields() -> None:
    instructions = PROMPTS.prompts["extraction"].instructions
    assert (
        "A field marked (list) may have several found items, one per entry, each with its own "
        "quote." in instructions
    )


# --- the stage -----------------------------------------------------------------------------------

OWN = "https://www.acme.example/about"
PRESS = "https://www.trade-press.example/acme"  # after OWN in the canonical order (url)
OWN_TEXT = "Acme Supplies SA runs its plant in Newnan, Georgia (USA)."
PRESS_TEXT = "Acme Supplies SA also operates a plant in Newnan, GA and a plant in Lerma, Mexico."


def _stage(concurrency: int, groups_per_call: int = 1) -> Any:
    return make_extraction_stage(
        DEFINITION,
        PROMPTS,
        ExtractionSettings(
            max_input_chars=20_000,
            groups_per_call=groups_per_call,
            extract_concurrency=concurrency,
        ),
    )


def _run(
    engine: Engine,
    organisation_id: uuid.UUID,
    run_id: uuid.UUID,
    respond: Any,
    concurrency: int = 1,
    check_stop: Any = None,
    **options: Any,
) -> Any:
    adapter = scripted(respond)
    context = context_for(engine, organisation_id, run_id, providers_with(adapter))
    if check_stop is not None:
        context = replace(context, check_stop=check_stop)
    return _stage(concurrency, **options)(context), adapter


def _start(engine: Engine, **identity: Any) -> tuple[uuid.UUID, uuid.UUID]:
    organisation_id = create_organisation(engine)
    run_id = create_run(engine, organisation_id, stage="extraction", enqueue=False)
    set_identity(engine, run_id, **{"website": "https://www.acme.example", **identity})
    return organisation_id, run_id


def _facts(engine: Engine, run_id: uuid.UUID) -> list[Fact]:
    with Session(engine) as db:
        return list(db.scalars(select(Fact).where(Fact.run_id == run_id)))


def _plants(engine: Engine, run_id: uuid.UUID) -> list[Fact]:
    return grouped(_facts(engine, run_id), lambda fact: fact.field).get(PLANTS, [])


def _answer_two_sources(asked: Asked) -> list[dict[str, Any]]:
    if PLANTS not in asked.fields:
        return []
    if "runs its plant in Newnan" in asked.text:
        quote = "runs its plant in Newnan, Georgia (USA)"
        return [item(PLANTS, "Newnan, Georgia (USA)", quote, asked.source_id)]
    return [
        item(PLANTS, "Newnan, GA", "also operates a plant in Newnan, GA", asked.source_id),
        item(PLANTS, "Lerma, Mexico", "a plant in Lerma, Mexico", asked.source_id),
    ]


@pytest.mark.parametrize("concurrency", [1, 4])
def test_two_spellings_of_one_site_give_one_entry_with_the_first_quote(
    engine: Engine, concurrency: int
) -> None:
    organisation_id, run_id = _start(engine)
    own = add_source(engine, organisation_id, run_id, OWN, OWN_TEXT)
    press = add_source(engine, organisation_id, run_id, PRESS, PRESS_TEXT)

    _run(engine, organisation_id, run_id, _answer_two_sources, concurrency)

    plants = _plants(engine, run_id)
    assert [(f.field, f.value) for f in plants] == [
        (PLANTS, "Newnan, Georgia (USA)"),
        ("production_sites#2", "Lerma, Mexico"),
    ]
    first, second = plants
    assert first.quote == "runs its plant in Newnan, Georgia (USA)" and first.source_id == own
    assert first.source_type == "supplier_claim" and first.status == "proposed"
    assert second.source_id == press and second.source_type == "third_party"
    # The duplicate is not a failure.
    assert run_row(engine, run_id).grounding_failures == 0
    assert run_row(engine, run_id).invalid_items == 0


def _entries_for(stored: list[Fact]) -> list[tuple[str, str | None, str | None, str | None]]:
    return [(f.field, f.value, f.source_type, f.group_level) for f in stored]


def test_concurrency_one_and_n_store_identical_entries(engine: Engine) -> None:
    results = []
    for concurrency in (1, 3):
        organisation_id, run_id = _start(engine)
        add_source(engine, organisation_id, run_id, OWN, OWN_TEXT)
        add_source(engine, organisation_id, run_id, PRESS, PRESS_TEXT)
        _run(engine, organisation_id, run_id, _answer_two_sources, concurrency, groups_per_call=0)
        results.append(_entries_for(_plants(engine, run_id)))
    assert results[0] == results[1] and len(results[0]) == 2


SITES = [
    "Alder", "Birch", "Cedar", "Douglas", "Elm", "Fir", "Ginkgo",
    "Hazel", "Iroko", "Juniper", "Kauri", "Larch", "Maple", "Nutmeg",
]  # fmt: skip


@pytest.mark.parametrize("concurrency", [1, 4])
def test_fourteen_sites_give_twelve_entries_and_two_counted_over_the_cap(
    engine: Engine, concurrency: int, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=STAGE_LOGGER)
    organisation_id, run_id = _start(engine)
    text = " ".join(f"Acme Supplies SA operates a plant in {name}." for name in SITES)
    add_source(engine, organisation_id, run_id, OWN, text)

    def answer(asked: Asked) -> list[dict[str, Any]]:
        if PLANTS not in asked.fields:
            return []
        return [
            item(PLANTS, name, f"operates a plant in {name}", asked.source_id) for name in SITES
        ]

    _run(engine, organisation_id, run_id, answer, concurrency)

    plants = _plants(engine, run_id)
    assert [f.value for f in plants] == SITES[:12]
    assert [f.field for f in plants] == [entry_key(PLANTS, n) for n in range(1, 13)]
    line = next(r.getMessage() for r in caplog.records if "production_footprint" in r.getMessage())
    assert "list_over_cap=2" in line
    # Counts only: never a site name in the log line.
    assert "Maple" not in line and "Nutmeg" not in line


GROUP = "Acme Group plc"
GROUP_SITE = "https://www.acmegroup.example"
ENTITY_SITE = "https://www.acmesupplies.example"


def test_a_group_level_entry_an_entity_entry_and_a_sister_entity_entry_side_by_side(
    engine: Engine,
) -> None:
    organisation_id, run_id = _start(
        engine, website=ENTITY_SITE, country="FR", group_name=GROUP, group_website=GROUP_SITE
    )
    # Canonical order (url): the group's website, the entity's website, the trade press.
    add_source(
        engine,
        organisation_id,
        run_id,
        f"{GROUP_SITE}/locations",
        "Acme Group plc runs an injection-moulding plant in Hamburg-Harburg, Germany.",
    )
    add_source(
        engine,
        organisation_id,
        run_id,
        f"{ENTITY_SITE}/about",
        "Acme Supplies SA moulds closures in its plant in Lyon, France.",
    )
    add_source(
        engine,
        organisation_id,
        run_id,
        "https://www.press.example/acme-kunshan",
        "Acme Supplies GmbH, the closure maker based in Mainz, has opened a new production "
        "plant in Kunshan, China.",
    )

    def answer(asked: Asked) -> list[dict[str, Any]]:
        if PLANTS not in asked.fields:
            return []
        if "Hamburg" in asked.text:
            quote = "runs an injection-moulding plant in Hamburg-Harburg, Germany"
            return [item(PLANTS, "Hamburg-Harburg, Germany", quote, asked.source_id)]
        if "Lyon" in asked.text:
            quote = "moulds closures in its plant in Lyon, France"
            return [item(PLANTS, "Lyon, France", quote, asked.source_id)]
        quote = "has opened a new production plant in Kunshan, China"
        return [item(PLANTS, "Kunshan, China", quote, asked.source_id)]

    _run(engine, organisation_id, run_id, answer)

    assert _entries_for(_plants(engine, run_id)) == [
        (PLANTS, "Hamburg-Harburg, Germany", "supplier_claim", GROUP),
        ("production_sites#2", "Lyon, France", "supplier_claim", None),
        ("production_sites#3", "Kunshan, China", "third_party", "Acme Supplies GmbH"),
    ]


def test_each_entry_is_judged_like_any_other_value(engine: Engine) -> None:
    organisation_id, run_id = _start(engine)
    add_source(engine, organisation_id, run_id, OWN, OWN_TEXT)

    def answer(asked: Asked) -> list[dict[str, Any]]:
        if PLANTS not in asked.fields:
            return []
        return [
            item(PLANTS, "Newnan", "runs its plant in Newnan, Georgia (USA)", asked.source_id),
            item(
                PLANTS, "Leeds", "runs its plant in Leeds, England", asked.source_id
            ),  # not quoted
        ]

    _run(engine, organisation_id, run_id, answer)

    assert [f.value for f in _plants(engine, run_id)] == ["Newnan"]
    assert run_row(engine, run_id).grounding_failures == 1


def test_a_numbered_field_from_the_model_is_invalid(engine: Engine) -> None:
    organisation_id, run_id = _start(engine)
    add_source(engine, organisation_id, run_id, OWN, OWN_TEXT)

    def answer(asked: Asked) -> list[dict[str, Any]]:
        if PLANTS not in asked.fields:
            return []
        quote = "runs its plant in Newnan, Georgia (USA)"
        return [
            item(PLANTS, "Newnan", quote, asked.source_id),
            item("production_sites#2", "Newnan, GA", quote, asked.source_id),
        ]

    _run(engine, organisation_id, run_id, answer)

    plants = _plants(engine, run_id)
    assert [(f.field, f.value) for f in plants] == [(PLANTS, "Newnan")]
    assert run_row(engine, run_id).invalid_items == 1


def test_with_no_value_kept_the_list_field_holds_one_not_found_fact(engine: Engine) -> None:
    organisation_id, run_id = _start(engine)
    add_source(engine, organisation_id, run_id, OWN, "Acme Supplies SA makes closures.")

    _run(engine, organisation_id, run_id, lambda asked: [not_found(n) for n in asked.fields])

    plants = _plants(engine, run_id)
    assert [(f.field, f.status, f.value) for f in plants] == [(PLANTS, "not_found", None)]


def test_a_run_stopped_part_way_keeps_the_entries_already_kept(engine: Engine) -> None:
    organisation_id, run_id = _start(engine)
    add_source(engine, organisation_id, run_id, OWN, OWN_TEXT)
    add_source(engine, organisation_id, run_id, PRESS, PRESS_TEXT)
    calls = {"n": 0}

    def check_stop() -> None:
        calls["n"] += 1
        if calls["n"] > 1:  # the budget ends before the second call
            raise RunBudgetExhausted

    with pytest.raises(RunBudgetExhausted):
        _run(
            engine,
            organisation_id,
            run_id,
            _answer_two_sources,
            check_stop=check_stop,
            groups_per_call=0,
        )

    facts = _facts(engine, run_id)
    assert [(f.field, f.value) for f in facts] == [(PLANTS, "Newnan, Georgia (USA)")]
    # Never a not_found for a field that was not examined.
    assert all(f.status == "proposed" for f in facts)


def test_a_list_field_stays_requested_until_it_is_full(engine: Engine) -> None:
    organisation_id, run_id = _start(engine)
    add_source(engine, organisation_id, run_id, OWN, OWN_TEXT)
    add_source(engine, organisation_id, run_id, PRESS, PRESS_TEXT)

    _result, adapter = _run(engine, organisation_id, run_id, _answer_two_sources)

    plants_asked = [a.source_id for a in adapter.asked if PLANTS in a.fields]
    assert len(plants_asked) == 2  # still asked of the second source after one entry


# --- values that only count the sites ----------------------------------------------------------


def merged(*values: str) -> list[str]:
    entries: list[str] = []
    for value in values:
        add_entry(entries, value, str)
    return entries


def test_the_same_total_is_one_entry_and_the_one_with_the_countries_stays() -> None:
    assert merged(
        "31 production sites, with local sales teams in more than 100 countries",
        "31 production sites in 26 countries",
        "31 production sites in 26 countries worldwide",
        "26 production plants, serving customers in over 100 countries",
        "24 factories in 21 countries worldwide",
    ) == [
        "31 production sites in 26 countries",
        "26 production plants, serving customers in over 100 countries",
        "24 factories in 21 countries worldwide",
    ]
    assert merged("31 sites de production dans 26 pays", "31 usines") == [
        "31 sites de production dans 26 pays"
    ]


@pytest.mark.parametrize(
    "values",
    [
        ("31 plants in 26 countries", "31 plants in 25 countries"),  # they disagree
        ("over 30 plants", "30 plants"),
        ("3 plants in Lyon", "3 plants in Newnan"),  # places, not totals
        ("31 plants", "Newnan, Georgia (USA)"),
    ],
)
def test_values_that_differ_stay_separate_entries(values: tuple[str, str]) -> None:
    assert merged(*values) == list(values)
