"""Contract test: the activation, package and refusal answers match openapi.yaml (#41, part 2)."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from app.config import Settings
from tests.activation.support import (
    ACTIVATION,
    activate,
    activation,
    hosted_client,
    me,
    organisation_member,
    publish_organisation_documents,
)
from tests.auth_support import send_with_session
from tests.contract.test_auth_contract import assert_matches_contract
from tests.contract.test_openapi_contract import load_contract
from tests.documents.support import admin_token, publish
from tests.documents.test_contract import check
from tests.support import UNREACHABLE_DATABASE_URL, make_client

PACKAGE = "/admin/organisations/{id}/acceptance-package"


def test_every_member_operation_declares_the_organisation_refusal() -> None:
    contract = load_contract()
    exempt = {
        ("/auth/me", "get"),
        ("/auth/logout", "post"),
        ("/organisation/activation", "get"),
        ("/organisation/activation", "post"),
        # A member can always delete their data (#43): 403 is `members_only` only.
        ("/runs/{id}", "delete"),
        ("/organisation/data-deletion/preview", "get"),
        ("/organisation/data-deletion", "post"),
        ("/organisation/data-deletion/latest", "get"),
        ("/organisation/data-deletion/{id}", "get"),
    }
    refusal = "#/components/schemas/OrganisationAcceptanceRequired"
    checked = 0
    for path, item in contract["paths"].items():
        for method, operation in item.items():
            if not operation.get("security") or path.startswith("/admin/"):
                continue
            if (path, method) in exempt:
                # Never refused for the organisation's state (only, for POST activation, when the
                # member is not the representative).
                declared = operation["responses"].get("403", {})
                assert refusal not in str(declared), (method, path)
                continue
            response = operation["responses"]["403"]
            if "$ref" in response:
                response = contract["components"]["responses"][response["$ref"].rsplit("/", 1)[1]]
            schema = response["content"]["application/json"]["schema"]
            refs = [schema.get("$ref")] + [option["$ref"] for option in schema.get("oneOf", [])]
            assert refusal in refs, (method, path)
            checked += 1
    assert checked >= 25


def test_activation_responses_match_the_contract(engine: Engine, settings: Settings) -> None:
    client = hosted_client(engine, settings)
    documents = publish_organisation_documents(client, engine)
    member, token = organisation_member(engine)
    _, later = organisation_member(engine, organisation_id=member.organisation_id)

    check(activation(client, later), ACTIVATION, "get", 200)
    check(activate(client, later, documents), ACTIVATION, "post", 403)
    check(activation(client, token), ACTIVATION, "get", 200)
    check(activation(client, token, "de"), ACTIVATION, "get", 422)
    check(send_with_session(client, "GET", f"{ACTIVATION}?lang=en", None), ACTIVATION, "get", 401)
    check(activate(client, token, [str(uuid.uuid4())]), ACTIVATION, "post", 409)
    check(activate(client, token, documents, authority_confirmed=False), ACTIVATION, "post", 422)
    check(send_with_session(client, "POST", ACTIVATION, None, json={}), ACTIVATION, "post", 401)
    check(activate(client, token, documents), ACTIVATION, "post", 201)
    check(activate(client, token, documents), ACTIVATION, "post", 409)
    check(send_with_session(client, "GET", "/auth/me", token), "/auth/me", "get", 200)
    publish(client, engine, kind="terms", material=True)
    renewal = activation(client, token)
    check(renewal, ACTIVATION, "get", 200)
    assert renewal.json()["renewal"]["changed"]


def test_the_self_hosted_answers_match_the_contract(client: TestClient, engine: Engine) -> None:
    _, token = organisation_member(engine, status="active")

    check(activation(client, token), ACTIVATION, "get", 409)
    check(activate(client, token, [str(uuid.uuid4())]), ACTIVATION, "post", 409)


def test_package_responses_match_the_contract(engine: Engine, settings: Settings) -> None:
    client = hosted_client(engine, settings)
    documents = publish_organisation_documents(client, engine)
    member, token = organisation_member(engine)
    concrete = f"/admin/organisations/{member.organisation_id}/acceptance-package"
    administrator = admin_token(engine)

    check(send_with_session(client, "GET", concrete, administrator), PACKAGE, "get", 409)
    check(send_with_session(client, "GET", concrete, token), PACKAGE, "get", 403)
    check(send_with_session(client, "GET", concrete, None), PACKAGE, "get", 401)
    unknown = f"/admin/organisations/{uuid.uuid4()}/acceptance-package"
    check(send_with_session(client, "GET", unknown, administrator), PACKAGE, "get", 404)
    activate(client, token, documents)
    package = send_with_session(client, "GET", concrete, administrator)
    assert package.status_code == 200
    assert package.headers["content-type"] == "application/zip"
    declared = load_contract()["paths"][PACKAGE]["get"]["responses"]["200"]
    assert "application/zip" in declared["content"]
    assert "Content-Disposition" in declared["headers"]


@pytest.mark.parametrize(
    ("method", "path", "template", "body"),
    [
        ("GET", "/organisation", "/organisation", None),
        ("GET", "/runs", "/runs", None),
        ("POST", "/runs", "/runs", {"identity_id": str(uuid.uuid4())}),
        ("GET", f"/users/{uuid.uuid4()}", "/users/{id}", None),
        ("POST", "/me/acceptances", "/me/acceptances", {}),
    ],
)
@pytest.mark.parametrize("status", ["pending_activation", "acceptance_renewal_required"])
def test_the_organisation_refusal_matches_the_contract(
    engine: Engine,
    settings: Settings,
    method: str,
    path: str,
    template: str,
    body: dict[str, str] | None,
    status: str,
) -> None:
    client = hosted_client(engine, settings)
    _, token = organisation_member(engine, status=status)
    assert me(client, token)["organisation_acceptance_required"] is not None

    kwargs = {"json": body} if body is not None else {}
    response = send_with_session(client, method, path, token, **kwargs)

    assert response.status_code == 403, response.text
    assert_matches_contract(response, template, method.lower())


@pytest.mark.parametrize(
    ("method", "path"), [("GET", f"{ACTIVATION}?lang=en"), ("POST", ACTIVATION)]
)
def test_503_matches_the_contract(method: str, path: str) -> None:
    unreachable = make_client(database_url=UNREACHABLE_DATABASE_URL)
    body = {
        "legal_entity": {"legal_name": "Example", "country": "FR"},
        "language": "en",
        "document_version_ids": [str(uuid.uuid4())],
        "authority_confirmed": True,
    }
    kwargs = {"json": body} if method == "POST" else {}

    response = send_with_session(unreachable, method, path, "x" * 43, **kwargs)

    assert response.status_code == 503
    assert_matches_contract(response, ACTIVATION, method.lower())
