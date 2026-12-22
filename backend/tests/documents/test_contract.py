"""Contract test: the documents and acceptances endpoints, and the account-rules refusal, answer as
openapi.yaml describes (#41)."""

import uuid
from dataclasses import replace

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from app.config import Settings
from tests.auth_support import send_with_session
from tests.contract.test_auth_contract import assert_matches_contract
from tests.contract.test_openapi_contract import load_contract
from tests.documents.support import (
    PUBLISH,
    accept,
    admin_token,
    member_with_token,
    publish,
    published_id,
)
from tests.support import UNREACHABLE_DATABASE_URL, make_client


def check(response: httpx2.Response, path: str, method: str, status: int) -> None:
    assert response.status_code == status, response.text
    assert_matches_contract(response, path, method)


def test_the_document_reads_are_public_in_the_contract() -> None:
    paths = load_contract()["paths"]

    for path in ("/documents", "/documents/{id}/file", "/documents/{kind}/current"):
        assert "security" not in paths[path]["get"], path
    assert paths["/me/acceptances"]["post"]["security"] == [{"sessionCookie": []}]
    # Never refused for the rules; only (#41 part 2) while the organisation is not active.
    refusal = paths["/me/acceptances"]["post"]["responses"]["403"]["content"]["application/json"]
    assert refusal["schema"] == {"$ref": "#/components/schemas/OrganisationAcceptanceRequired"}
    assert "403" not in paths["/auth/me"]["get"]["responses"]


def test_every_member_operation_declares_the_account_rules_refusal() -> None:
    contract = load_contract()
    exempt = {
        ("/auth/me", "get"),
        ("/auth/logout", "post"),
        ("/me/acceptances", "post"),
        ("/organisation/activation", "get"),
        ("/organisation/activation", "post"),
        # A member can always delete their data (#43): 403 is `members_only` only.
        ("/runs/{id}", "delete"),
        ("/organisation/data-deletion/preview", "get"),
        ("/organisation/data-deletion", "post"),
        ("/organisation/data-deletion/latest", "get"),
        ("/organisation/data-deletion/{id}", "get"),
    }
    refusal = "#/components/schemas/AccountRulesNotAccepted"
    checked = 0
    for path, item in contract["paths"].items():
        for method, operation in item.items():
            if not operation.get("security") or path.startswith("/admin/"):
                continue
            if (path, method) in exempt:
                continue
            response = operation["responses"].get("403")
            assert response is not None, (method, path)
            if "$ref" in response:
                response = contract["components"]["responses"][response["$ref"].rsplit("/", 1)[1]]
            schema = response["content"]["application/json"]["schema"]
            refs = [schema.get("$ref")] + [option["$ref"] for option in schema.get("oneOf", [])]
            assert refusal in refs, (method, path)
            checked += 1
    assert checked >= 25


def test_publishing_responses_match_the_contract(
    client: TestClient, engine: Engine, settings: Settings
) -> None:
    path = PUBLISH
    check(publish(client, engine, version="1"), path, "post", 201)
    check(publish(client, engine, version="1"), path, "post", 409)
    check(publish(client, engine, kind="cookies"), path, "post", 422)
    _, member = member_with_token(engine)
    check(publish(client, engine, token=member), path, "post", 403)
    check(send_with_session(client, "POST", path, None, json={}), path, "post", 401)
    small = make_client(settings=replace(settings, document_max_bytes=4), engine=engine)
    check(publish(small, engine, content=b"[Placeholder]"), path, "post", 413)
    unreachable = make_client(database_url=UNREACHABLE_DATABASE_URL)
    check(publish(unreachable, engine, token="x" * 43), path, "post", 503)


def test_reading_responses_match_the_contract(client: TestClient, engine: Engine) -> None:
    version_id = published_id(publish(client, engine))
    client.cookies.clear()

    check(client.get("/documents"), "/documents", "get", 200)
    current = "/documents/{kind}/current"
    check(client.get("/documents/account_rules/current?lang=en"), current, "get", 200)
    check(client.get("/documents/account_rules/current?lang=fr"), current, "get", 404)
    check(client.get("/documents/account_rules/current?lang=de"), current, "get", 422)
    check(client.get(f"/documents/{uuid.uuid4()}/file"), "/documents/{id}/file", "get", 404)
    file = client.get(f"/documents/{version_id}/file")
    assert file.status_code == 200
    declared = load_contract()["paths"]["/documents/{id}/file"]["get"]["responses"]["200"]
    assert {"Content-Disposition", "X-Content-Type-Options"} <= set(declared["headers"])


def test_acceptance_responses_match_the_contract(client: TestClient, engine: Engine) -> None:
    path, item = "/me/acceptances", "/me/acceptances/{id}"
    rules = published_id(publish(client, engine))
    member, token = member_with_token(engine)
    _, outsider = member_with_token(engine)

    check(send_with_session(client, "GET", path, token), path, "get", 403)
    check(accept(client, token, str(uuid.uuid4())), path, "post", 409)
    check(send_with_session(client, "POST", path, token, json={}), path, "post", 422)
    check(send_with_session(client, "POST", path, None, json={}), path, "post", 401)
    created = accept(client, token, rules)
    check(created, path, "post", 201)
    check(accept(client, token, rules), path, "post", 200)
    check(send_with_session(client, "GET", path, token), path, "get", 200)
    check(
        send_with_session(client, "GET", f"{path}/{created.json()['id']}", token), item, "get", 200
    )
    accept(client, outsider, rules)
    check(
        send_with_session(client, "GET", f"{path}/{created.json()['id']}", outsider),
        item,
        "get",
        404,
    )

    admin_path = "/admin/organisations/{id}/acceptances"
    concrete = f"/admin/organisations/{member.organisation_id}/acceptances"
    check(send_with_session(client, "GET", concrete, admin_token(engine)), admin_path, "get", 200)
    check(send_with_session(client, "GET", concrete, token), admin_path, "get", 403)
    check(
        send_with_session(
            client, "GET", f"/admin/organisations/{uuid.uuid4()}/acceptances", admin_token(engine)
        ),
        admin_path,
        "get",
        404,
    )


@pytest.mark.parametrize(
    ("method", "path", "template", "body"),
    [
        ("GET", "/organisation", "/organisation", None),
        ("GET", "/runs", "/runs", None),
        ("POST", "/runs", "/runs", {"identity_id": str(uuid.uuid4())}),
        ("GET", f"/runs/{uuid.uuid4()}/sources", "/runs/{id}/sources", None),
        ("GET", f"/users/{uuid.uuid4()}", "/users/{id}", None),
    ],
)
def test_the_account_rules_refusal_matches_the_contract(
    client: TestClient,
    engine: Engine,
    method: str,
    path: str,
    template: str,
    body: dict[str, str] | None,
) -> None:
    publish(client, engine)
    _, token = member_with_token(engine)
    me = send_with_session(client, "GET", "/auth/me", token)
    check(me, "/auth/me", "get", 200)
    assert me.json()["account_rules_acceptance_required"] is True

    kwargs = {"json": body} if body is not None else {}
    response = send_with_session(client, method, path, token, **kwargs)

    check(response, template, method.lower(), 403)
    assert response.json()["reason"] == "account_rules_not_accepted"


@pytest.mark.parametrize(
    ("method", "path", "template"),
    [
        ("GET", "/documents", "/documents"),
        ("GET", "/documents/terms/current?lang=en", "/documents/{kind}/current"),
        ("GET", f"/documents/{uuid.uuid4()}/file", "/documents/{id}/file"),
    ],
)
def test_503_matches_the_contract(method: str, path: str, template: str) -> None:
    response = make_client(database_url=UNREACHABLE_DATABASE_URL).request(method, path)

    check(response, template, method.lower(), 503)
