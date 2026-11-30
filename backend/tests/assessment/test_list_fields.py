"""The assessment receives every entry of a list field as a fact of its own (#230): one line per
entry, with its own id, the field id and label (never `<field id>#<n>`), its value, quote and group
level; a statement may cite several entries; the single-site rule of #191 is unchanged."""

import json
import uuid

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.assessment.rules import ASSESSMENT_KINDS, FactView, Tally, validate
from app.assessment.stage import facts_text, load_run
from app.db import Database
from app.list_fields import entry_key
from app.llm_schemas import AssessmentStatement
from app.models import Fact
from app.providers.fake import FakeStructuringAdapter
from tests.assessment.test_stage import items_of, run_stage
from tests.factories import create_organisation
from tests.runs_support import create_run

PLANTS = "production_sites"
SITES = [
    ("Montclair-sur-Loire, France", "Our Montclair-sur-Loire plant moulds closures", None),
    ("Penang, Malaysia", "is investing in a new plant in Penang, Malaysia", None),
    ("Hamburg-Harburg, Germany", "runs its plant in Hamburg-Harburg", "Aldermoor Group SE"),
]


def setup(engine: Engine, plants: bool = True) -> tuple[uuid.UUID, uuid.UUID, list[uuid.UUID]]:
    organisation_id = create_organisation(engine)
    run_id = create_run(engine, organisation_id, stage="assessment", enqueue=False)
    ids = []
    with Session(engine) as db:
        if plants:
            # Stored out of order: the assessment reads them by entry number.
            for n in (3, 1, 2):
                value, quote, group = SITES[n - 1]
                fact = Fact(
                    run_id=run_id,
                    organisation_id=organisation_id,
                    section="production_footprint",
                    field=entry_key(PLANTS, n),
                    status="proposed",
                    value=value,
                    quote=quote,
                    group_level=group,
                )
                db.add(fact)
                db.flush()
                ids.append((n, fact.id))
        else:
            db.add(
                Fact(
                    run_id=run_id,
                    organisation_id=organisation_id,
                    section="production_footprint",
                    field=PLANTS,
                    status="not_found",
                )
            )
        db.add(
            Fact(
                run_id=run_id,
                organisation_id=organisation_id,
                section="certifications",
                field="quality_management",
                status="proposed",
                value="ISO 9001",
                quote="certified ISO 9001",
            )
        )
        db.commit()
    return organisation_id, run_id, [fact_id for _n, fact_id in sorted(ids)]


def test_the_facts_text_has_one_line_per_entry_under_the_field_id(engine: Engine) -> None:
    _organisation_id, run_id, ids = setup(engine)

    data = load_run(Database(None, engine), run_id, set())
    assert data is not None
    text = facts_text(data.facts, {PLANTS: "Production sites"})

    lines = [line for line in text.splitlines() if "field=production_sites" in line]
    assert len(lines) == 3
    for line, fact_id, (value, quote, group) in zip(lines, ids, SITES, strict=True):
        assert f"id={fact_id} | field=production_sites (Production sites)" in line
        assert f"value={value}" in line and f'quote="{quote}"' in line
        assert (f'group_level="{group}"' in line) is (group is not None)
    assert "production_sites#" not in text  # no stored key ever reaches the model


def test_a_list_field_with_no_entry_is_named_once_among_the_missing(engine: Engine) -> None:
    _organisation_id, run_id, _ids = setup(engine, plants=False)

    data = load_run(Database(None, engine), run_id, set())
    assert data is not None
    text = facts_text(data.facts, {PLANTS: "Production sites"})

    assert text.count("production_sites") == 1
    assert "No public evidence found for: production_sites (Production sites)" in text


def test_a_statement_citing_entries_one_and_three_is_kept(engine: Engine) -> None:
    organisation_id, run_id, ids = setup(engine)
    statement = {
        "kind": "strength",
        "text": "Plants in France and, at group level, in Germany.",
        "cited_fact_ids": [str(ids[0]), str(ids[2])],
    }
    adapter = FakeStructuringAdapter(
        [json.dumps({"statements": [statement]}), json.dumps({"statements": []})]
    )

    run_stage(engine, organisation_id, run_id, adapter)

    (kept,) = [item for item in items_of(engine, run_id) if item.kind == "strength"]
    assert kept.cited_fact_ids == [str(ids[0]), str(ids[2])]


def test_the_single_site_rule_still_holds_with_several_entries() -> None:
    facts = {
        "a": FactView("a", PLANTS, "proposed", "Penang", "a new plant in Penang"),
        "b": FactView("b", PLANTS, "proposed", "Lyon", "our plant in Lyon"),
    }
    claim = AssessmentStatement(
        kind="weakness", text="The supplier has only one plant.", cited_fact_ids=["a", "b"]
    )
    tally = Tally()

    kept = validate([claim], ASSESSMENT_KINDS, facts, None, "en", tally)

    assert kept == [] and tally.rejected == 1
