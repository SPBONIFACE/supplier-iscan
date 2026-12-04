"""Contract test (#46): the suppression-entry endpoints answer as openapi.yaml describes."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from tests.admin_support import sign_in
from tests.auth_support import send_with_session
from tests.contract.test_openapi_contract import load_contract
from tests.contract.test_organisations_contract import check
from tests.support import UNREACHABLE_DATABASE_URL, make_client

PATH = "/admin/suppression-entries"
ITEM = "/admin/suppression-entries/{id}"
HISTORY = "/admin/suppression-entries/history"
STATUS = "/admin/suppression-entries/{id}/status"


def test_the_contract_lists_the_part_a_endpoints_and_their_answers() -> None:
    paths = load_contract()["paths"]

    assert set(paths[PATH]["post"]["responses"]) >= {"201", "401", "403", "409", "422"}
    assert set(paths[PATH]["get"]["responses"]) >= {"200", "401", "403"}
    assert set(paths[ITEM]["delete"]["responses"]) >= {"204", "401", "403", "404", "422"}
    assert paths[ITEM]["delete"]["requestBody"]["required"] is True
    assert set(paths[HISTORY]["get"]["responses"]) >= {"200", "401", "403"}
    assert set(paths[STATUS]["get"]["responses"]) >= {"200", "401", "403", "404"}
    status_schema = load_contract()["components"]["schemas"]["SuppressionEntryStatus"]
    assert status_schema["properties"]["status"]["enum"] == ["pending", "completed", "failed"]
    assert set(status_schema["properties"]) == {"status", "profiles_affected"}


def test_suppression_responses_match_the_contract(client: TestClient, engine: Engine) -> None:
    sign_in(client, engine, role="admin")
    body = {"kind": "domain", "value": "annuaire.example", "reason": "Takedown, ref. T-020"}

    created = client.post(PATH, json=body)
    check(created, PATH, "post", 201)
    check(client.post(PATH, json=body), PATH, "post", 409)
    check(client.post(PATH, json={**body, "value": "not a domain"}), PATH, "post", 422)
    check(client.get(PATH), PATH, "get", 200)
    entry_id = created.json()["id"]
    check(client.get(f"{PATH}/{entry_id}/status"), STATUS, "get", 200)
    check(client.get(f"{PATH}/{uuid.uuid4()}/status"), STATUS, "get", 404)
    check(client.request("DELETE", f"{PATH}/{entry_id}", json={"reason": ""}), ITEM, "delete", 422)
    removed = client.request("DELETE", f"{PATH}/{entry_id}", json={"reason": "Withdrawn"})
    assert removed.status_code == 204 and removed.content == b""
    check(
        client.request("DELETE", f"{PATH}/{entry_id}", json={"reason": "again"}),
        ITEM,
        "delete",
        404,
    )
    check(client.get(HISTORY), HISTORY, "get", 200)

    check(send_with_session(client, "GET", PATH, None), PATH, "get", 401)
    sign_in(client, engine, role="member")
    check(client.get(PATH), PATH, "get", 403)
    check(client.post(PATH, json=body), PATH, "post", 403)
    check(client.get(HISTORY), HISTORY, "get", 403)
    check(client.get(f"{PATH}/{entry_id}/status"), STATUS, "get", 403)
    check(
        client.request("DELETE", f"{PATH}/{uuid.uuid4()}", json={"reason": "r"}),
        ITEM,
        "delete",
        403,
    )
    # Last: this helper clears the client's cookie jar.
    check(send_with_session(client, "GET", f"{PATH}/{entry_id}/status", None), STATUS, "get", 401)


@pytest.mark.parametrize(
    ("method", "path", "template", "body"),
    [
        ("GET", PATH, PATH, None),
        ("POST", PATH, PATH, {"kind": "domain", "value": "annuaire.example", "reason": "r"}),
        ("GET", HISTORY, HISTORY, None),
        ("DELETE", f"{PATH}/{uuid.uuid4()}", ITEM, {"reason": "r"}),
        ("GET", f"{PATH}/{uuid.uuid4()}/status", STATUS, None),
    ],
)
def test_503_matches_the_contract(
    method: str, path: str, template: str, body: dict[str, str] | None
) -> None:
    client = make_client(database_url=UNREACHABLE_DATABASE_URL)
    kwargs = {"json": body} if body is not None else {}

    response = send_with_session(client, method, path, "some-token", **kwargs)

    check(response, template, method.lower(), 503)
