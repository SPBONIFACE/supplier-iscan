"""`group_scope` on every fact the API returns (#234): `group` when `group_level` names the confirmed
identity's parent group, `other_entity` when it names another entity of the group (#209), null for
an entity fact and for `not_found`. Derived when the fact is read: GET /runs/{id}/facts,
GET /comparison, PATCH /facts/{id}; a demo copy stored before #234 still reads."""

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.demo.build import strip_facts
from app.models import Fact, ProfileRun, SupplierIdentity
from app.runs.routes import FactOut, fact_out, group_scope
from tests.auth_support import send_with_session
from tests.contract.test_auth_contract import assert_matches_contract
from tests.extraction.support import DEFINITION
from tests.factories import create_session, create_user
from tests.runs_support import create_run

GROUP = "Aldermoor Group SE"
SISTER = "Aldermoor UK Ltd"
PLANTS = "production_sites"
SECTION = "production_footprint"


@pytest.mark.parametrize(
    ("group_level", "group_name", "expected"),
    [
        (GROUP, GROUP, "group"),
        (SISTER, GROUP, "other_entity"),
        (None, GROUP, None),
        ("", GROUP, None),
        (None, None, None),
        (SISTER, None, "other_entity"),  # a label without a known parent group is not "the group"
        ("aldermoor group se", GROUP, "other_entity"),  # exact: the stored name is the group's
    ],
)
def test_group_scope_compares_group_level_with_the_parent_group(
    group_level: str | None, group_name: str | None, expected: str | None
) -> None:
    assert group_scope(group_level, group_name) == expected


def add_fact(
    engine: Engine,
    organisation_id: uuid.UUID,
    run_id: uuid.UUID,
    key: str,
    value: str | None,
    group_level: str | None = None,
) -> uuid.UUID:
    found = value is not None
    with Session(engine) as db:
        fact = Fact(
            organisation_id=organisation_id,
            run_id=run_id,
            section=SECTION,
            field=key,
            status="proposed" if found else "not_found",
            value=value,
            quote=f"Our plant in {value}" if found else None,
            source_url="https://www.aldermoor.example/sites" if found else None,
            source_type="supplier_claim" if found else None,
            group_level=group_level,
            publisher="aldermoor.example" if found else None,
        )
        db.add(fact)
        db.commit()
        return fact.id


def run_with_group(
    engine: Engine, organisation_id: uuid.UUID, group_name: str | None = GROUP
) -> tuple[uuid.UUID, dict[str, uuid.UUID]]:
    """A finished run whose identity has a parent group: an entity plant, a group plant, a sister
    plant (as three entries of the list field) and a field not found."""
    run_id = create_run(engine, organisation_id, legal_name="Aldermoor", status="completed",
                        enqueue=False)
    with Session(engine) as db:
        run = db.get(ProfileRun, run_id)
        assert run is not None
        identity = db.get(SupplierIdentity, run.identity_id)
        assert identity is not None
        identity.group_name = group_name
        db.commit()
    ids = {
        "entity": add_fact(engine, organisation_id, run_id, PLANTS, "Montclair-sur-Loire, France"),
        "group": add_fact(engine, organisation_id, run_id, f"{PLANTS}#2",
                          "Hamburg-Harburg, Germany", GROUP),
        "sister": add_fact(engine, organisation_id, run_id, f"{PLANTS}#3",
                           "Leeds, United Kingdom", SISTER),
        "missing": add_fact(engine, organisation_id, run_id, "capacity", None),
    }
    return run_id, ids


def scopes(facts: list[dict[str, Any]], ids: dict[str, uuid.UUID]) -> dict[str, str | None]:
    by_id = {fact["id"]: fact["group_scope"] for fact in facts}
    return {name: by_id[str(fact_id)] for name, fact_id in ids.items() if str(fact_id) in by_id}


EXPECTED = {"entity": None, "group": "group", "sister": "other_entity", "missing": None}


def test_the_facts_list_carries_the_group_scope(client: TestClient, engine: Engine) -> None:
    user = create_user(engine)
    token = create_session(engine, user.id)
    run_id, ids = run_with_group(engine, user.organisation_id)

    response = send_with_session(client, "GET", f"/runs/{run_id}/facts", token)

    assert response.status_code == 200
    assert_matches_contract(response, "/runs/{id}/facts", "get")
    items = response.json()["items"]
    assert all("group_scope" in item for item in items)
    found = scopes(items, ids)
    assert found == {name: EXPECTED[name] for name in found}
    assert {"entity", "group", "sister"} <= set(found)
    # `group_level` is unchanged: the source line keeps "Group level: <name>".
    by_id = {item["id"]: item for item in items}
    assert by_id[str(ids["group"])]["group_level"] == GROUP
    assert by_id[str(ids["sister"])]["group_level"] == SISTER


def test_without_a_parent_group_a_group_level_fact_is_another_entity(
    client: TestClient, engine: Engine
) -> None:
    user = create_user(engine)
    token = create_session(engine, user.id)
    run_id, ids = run_with_group(engine, user.organisation_id, group_name=None)

    items = send_with_session(client, "GET", f"/runs/{run_id}/facts", token).json()["items"]

    found = scopes(items, ids)
    assert found["group"] == "other_entity" and found["entity"] is None


def test_the_comparison_carries_the_group_scope_of_each_run(
    client: TestClient, engine: Engine
) -> None:
    user = create_user(engine)
    token = create_session(engine, user.id)
    first, first_ids = run_with_group(engine, user.organisation_id)
    second, second_ids = run_with_group(engine, user.organisation_id, group_name=SISTER)

    response = send_with_session(
        client, "GET", f"/comparison?run_ids={first}&run_ids={second}", token
    )

    assert response.status_code == 200
    assert_matches_contract(response, "/comparison", "get")
    columns = response.json()["items"]
    one = scopes(columns[0]["facts"], first_ids)
    two = scopes(columns[1]["facts"], second_ids)
    assert one["group"] == "group" and one["sister"] == "other_entity" and one["entity"] is None
    # Each column against its own identity's parent group.
    assert two["group"] == "other_entity" and two["sister"] == "group"


def test_a_review_answer_carries_the_group_scope(client: TestClient, engine: Engine) -> None:
    user = create_user(engine)
    token = create_session(engine, user.id)
    _run_id, ids = run_with_group(engine, user.organisation_id)

    approved = send_with_session(
        client, "PATCH", f"/facts/{ids['group']}", token, json={"status": "approved", "version": 1}
    )
    stale = send_with_session(
        client, "PATCH", f"/facts/{ids['sister']}", token, json={"status": "approved", "version": 9}
    )

    assert approved.status_code == 200
    assert_matches_contract(approved, "/facts/{id}", "patch")
    assert approved.json()["group_scope"] == "group"
    assert stale.status_code == 409
    assert stale.json()["current"]["group_scope"] == "other_entity"


def test_the_demo_copy_keeps_the_group_scope_and_an_older_copy_still_reads(
    engine: Engine,
) -> None:
    user = create_user(engine)
    run_id, _ids = run_with_group(engine, user.organisation_id)
    with Session(engine) as db:
        rows = list(db.scalars(select(Fact).where(Fact.run_id == run_id)))
    facts = [fact_out(row, False, "https://cert.example/", None, GROUP) for row in rows]

    copied, _ = strip_facts(facts, DEFINITION)

    by_value = {entry["value"]: entry["group_scope"] for entry in copied}
    assert by_value["Hamburg-Harburg, Germany"] == "group"
    assert by_value["Leeds, United Kingdom"] == "other_entity"
    # A demo copy stored before #234 has no `group_scope`: it reads as null (no tag), not a 500.
    older = {key: value for key, value in copied[0].items() if key != "group_scope"}
    assert FactOut.model_validate(older).group_scope is None
