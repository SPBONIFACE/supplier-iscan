"""The entries of a list field through the API (#230): GET /runs/{id}/facts, GET /comparison, PATCH
/facts/{id} and the demo copy. Every entry has its own id and version, and every entry shows the
field id, never its stored key `<field id>#<n>`."""

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.demo.build import strip_facts
from app.list_fields import entry_key
from app.models import Fact
from app.runs.routes import fact_out
from tests.auth_support import send_with_session
from tests.contract.test_auth_contract import assert_matches_contract
from tests.extraction.support import DEFINITION, FACT_FIELDS
from tests.factories import create_session, create_user
from tests.runs_support import create_run

PLANTS = "production_sites"
FETCHED = datetime(2026, 11, 11, 9, 0, tzinfo=UTC)


def add_fact(
    engine: Engine,
    organisation_id: uuid.UUID,
    run_id: uuid.UUID,
    key: str,
    value: str | None,
    section: str = "production_footprint",
) -> uuid.UUID:
    found = value is not None
    with Session(engine) as db:
        fact = Fact(
            organisation_id=organisation_id,
            run_id=run_id,
            section=section,
            field=key,
            status="proposed" if found else "not_found",
            value=value,
            quote=f"Our plant in {value}" if found else None,
            source_url="https://www.acme.example/locations" if found else None,
            source_type="supplier_claim" if found else None,
            publisher="acme.example" if found else None,
            fetched_at=FETCHED if found else None,
        )
        db.add(fact)
        db.commit()
        return fact.id


def run_with_plants(
    engine: Engine, organisation_id: uuid.UUID, sites: list[str], name: str = "Acme Supplies SA"
) -> tuple[uuid.UUID, list[uuid.UUID]]:
    """A finished run: founding year found, the plants as entries (inserted out of order), the
    legal form not found."""
    run_id = create_run(engine, organisation_id, legal_name=name, status="completed", enqueue=False)
    add_fact(engine, organisation_id, run_id, "legal_form", None, "company_overview")
    ids: dict[int, uuid.UUID] = {}
    for n in reversed(range(1, len(sites) + 1)):  # stored order must not matter
        ids[n] = add_fact(engine, organisation_id, run_id, entry_key(PLANTS, n), sites[n - 1])
    add_fact(engine, organisation_id, run_id, "founding_year", "2005", "company_overview")
    return run_id, [ids[n] for n in sorted(ids)]


def get(client: TestClient, token: str, path: str) -> Any:
    return send_with_session(client, "GET", path, token)


THREE = ["Montclair-sur-Loire, France", "Penang, Malaysia", "Hamburg-Harburg, Germany"]


def test_the_facts_list_returns_every_entry_under_the_field_id(
    client: TestClient, engine: Engine
) -> None:
    user = create_user(engine)
    token = create_session(engine, user.id)
    run_id, ids = run_with_plants(engine, user.organisation_id, THREE)

    response = get(client, token, f"/runs/{run_id}/facts")

    assert response.status_code == 200
    assert_matches_contract(response, "/runs/{id}/facts", "get")
    items = response.json()["items"]
    fields = [entry["field"] for entry in items]
    # Definition order; the list field's entries in a row, all with the field id.
    stored = [f for f in FACT_FIELDS if f in {"legal_form", "founding_year", PLANTS}]
    expected = [f for name in stored for f in ([name] * (3 if name == PLANTS else 1))]
    assert fields == expected
    assert not any("#" in field for field in fields)
    plants = [entry for entry in items if entry["field"] == PLANTS]
    assert [entry["value"] for entry in plants] == THREE
    assert [entry["id"] for entry in plants] == [str(i) for i in ids]
    assert all(entry["version"] == 1 for entry in plants)
    legal = next(entry for entry in items if entry["field"] == "legal_form")
    assert legal["status"] == "not_found" and legal["value"] is None


def test_eleven_entries_are_ordered_by_number(client: TestClient, engine: Engine) -> None:
    user = create_user(engine)
    token = create_session(engine, user.id)
    sites = [f"Site {n}" for n in range(1, 12)]
    run_id, _ids = run_with_plants(engine, user.organisation_id, sites)

    items = get(client, token, f"/runs/{run_id}/facts").json()["items"]

    # `#10` and `#11` after `#9`, never after the plain id by the text of the key.
    assert [entry["value"] for entry in items if entry["field"] == PLANTS] == sites


def test_the_comparison_returns_every_entry_and_a_not_found_field(
    client: TestClient, engine: Engine
) -> None:
    user = create_user(engine)
    token = create_session(engine, user.id)
    first, _ids = run_with_plants(engine, user.organisation_id, THREE, "First Supplier SA")
    second, _ = run_with_plants(engine, user.organisation_id, ["Lyon, France"], "Second SA")

    response = get(client, token, f"/comparison?run_ids={first}&run_ids={second}")

    assert response.status_code == 200
    assert_matches_contract(response, "/comparison", "get")
    columns = response.json()["items"]
    plants = [[f["value"] for f in c["facts"] if f["field"] == PLANTS] for c in columns]
    assert plants == [THREE, ["Lyon, France"]]
    assert all("#" not in f["field"] for column in columns for f in column["facts"])
    legal = [next(f for f in c["facts"] if f["field"] == "legal_form") for c in columns]
    assert [f["status"] for f in legal] == ["not_found", "not_found"]


def test_reviewing_entry_two_leaves_entries_one_and_three_untouched(
    client: TestClient, engine: Engine
) -> None:
    user = create_user(engine)
    token = create_session(engine, user.id)
    run_id, ids = run_with_plants(engine, user.organisation_id, THREE)

    approved = send_with_session(
        client, "PATCH", f"/facts/{ids[1]}", token, json={"status": "approved", "version": 1}
    )
    assert approved.status_code == 200
    assert_matches_contract(approved, "/facts/{id}", "patch")
    body = approved.json()
    assert body["field"] == PLANTS and body["status"] == "approved" and body["version"] == 2

    corrected = send_with_session(
        client,
        "PATCH",
        f"/facts/{ids[1]}",
        token,
        json={"status": "corrected", "value": "Penang (Batu Kawan), Malaysia", "version": 2},
    )
    assert corrected.status_code == 200 and corrected.json()["field"] == PLANTS

    stale = send_with_session(
        client, "PATCH", f"/facts/{ids[1]}", token, json={"status": "approved", "version": 1}
    )
    assert stale.status_code == 409
    assert stale.json()["current"]["field"] == PLANTS

    items = get(client, token, f"/runs/{run_id}/facts").json()["items"]
    plants = [entry for entry in items if entry["field"] == PLANTS]
    assert [(e["status"], e["version"]) for e in plants] == [
        ("proposed", 1),
        ("corrected", 3),
        ("proposed", 1),
    ]
    assert plants[1]["original_value"] == "Penang, Malaysia"
    assert [plants[0]["value"], plants[2]["value"]] == [THREE[0], THREE[2]]
    # The stored keys are unchanged by the review.
    with Session(engine) as db:
        keys = sorted(db.scalars(select(Fact.field).where(Fact.run_id == run_id)))
    assert keys == sorted(
        ["legal_form", "founding_year", PLANTS, "production_sites#2", "production_sites#3"]
    )


def test_a_run_stored_before_the_change_reads_as_before(client: TestClient, engine: Engine) -> None:
    """One fact per field, as every run stored before #230: unchanged."""
    user = create_user(engine)
    token = create_session(engine, user.id)
    run_id = create_run(engine, user.organisation_id, status="completed", enqueue=False)
    add_fact(engine, user.organisation_id, run_id, PLANTS, "Sarrebourg, France; Leeds")

    items = get(client, token, f"/runs/{run_id}/facts").json()["items"]

    assert [(e["field"], e["value"]) for e in items] == [(PLANTS, "Sarrebourg, France; Leeds")]


def test_the_demo_copy_keeps_every_entry(engine: Engine) -> None:
    user = create_user(engine)
    run_id, _ids = run_with_plants(engine, user.organisation_id, THREE)
    with Session(engine) as db:
        rows = list(db.scalars(select(Fact).where(Fact.run_id == run_id)))
    facts = [fact_out(row, False, "https://cert.example/") for row in rows]

    copied, ids = strip_facts(facts, DEFINITION)

    plants = [entry for entry in copied if entry["field"] == PLANTS]
    assert sorted(entry["value"] for entry in plants) == sorted(THREE)
    assert len({entry["id"] for entry in plants}) == 3 and len(ids) == len(rows)
