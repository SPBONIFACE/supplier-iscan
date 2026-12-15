"""Pending state and its order with the account-use rules (#41, criterion "Pending state").

On a hosted instance a member of an organisation that is not active gets 403 on every member
endpoint except `GET /auth/me`, `POST /auth/logout`, the public documents and the activation
endpoints; the account-use rules come only after activation. A self-hosted instance never refuses
for this reason and its activation endpoints answer 409.
"""

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from app.acceptances.rules import ACCOUNT_RULES_NOT_ACCEPTED_REASON
from app.activation.state import (
    ORGANISATION_NOT_ACTIVATED,
    ORGANISATION_NOT_ACTIVATED_REASON,
    RENEWAL_REQUIRED_MESSAGE,
    RENEWAL_REQUIRED_REASON,
)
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
from tests.documents.support import accept, publish, published_id
from tests.documents.test_enforcement import is_deletion, member_routes
from tests.factories import create_invitation, create_organisation, create_session, create_user
from tests.support import make_client

# The member endpoints reachable while the organisation is not active, besides the public
# documents (criterion).
EXEMPT = {
    ("GET", "/auth/me"),
    ("POST", "/auth/logout"),
    ("GET", ACTIVATION),
    ("POST", ACTIVATION),
}
REFUSALS = {
    "pending_activation": {
        "detail": ORGANISATION_NOT_ACTIVATED,
        "reason": ORGANISATION_NOT_ACTIVATED_REASON,
    },
    "acceptance_renewal_required": {
        "detail": RENEWAL_REQUIRED_MESSAGE,
        "reason": RENEWAL_REQUIRED_REASON,
    },
}


def organisation_status_code(client: TestClient, token: str) -> int:
    return send_with_session(client, "GET", "/organisation", token).status_code


@pytest.mark.parametrize("status", ["pending_activation", "acceptance_renewal_required"])
def test_every_member_endpoint_refuses_a_member_of_an_organisation_that_is_not_active(
    engine: Engine, settings: Settings, status: str
) -> None:
    client = hosted_client(engine, settings)
    _, token = organisation_member(engine, status=status)
    checked = []

    for method, path in member_routes(client):
        if (method, path) in EXEMPT or is_deletion(method, path):
            continue
        response = send_with_session(client, method, path, token, json={})
        assert response.status_code == 403, (method, path, response.status_code)
        assert response.json() == REFUSALS[status], (method, path)
        checked.append((method, path))

    assert len(checked) >= 25  # a guard against a route table that lists nothing
    assert ("GET", "/organisation") in checked
    assert ("POST", "/me/acceptances") in checked  # the account-use rules come after activation


@pytest.mark.parametrize("status", ["pending_activation", "acceptance_renewal_required"])
def test_the_exempt_endpoints_stay_reachable(
    engine: Engine, settings: Settings, status: str
) -> None:
    client = hosted_client(engine, settings)
    publish_organisation_documents(client, engine)
    _, token = organisation_member(engine, status=status)

    expected = "activation" if status == "pending_activation" else "renewal"
    assert me(client, token)["organisation_acceptance_required"] == expected
    assert send_with_session(client, "GET", "/documents", token).status_code == 200
    current = send_with_session(client, "GET", "/documents/terms/current?lang=en", token)
    assert current.status_code == 200
    file = send_with_session(client, "GET", f"/documents/{current.json()['id']}/file", token)
    assert file.status_code == 200
    assert activation(client, token).status_code == 200
    assert send_with_session(client, "POST", "/auth/logout", token).status_code == 204


def test_the_organisation_is_activated_first_then_the_account_use_rules_are_accepted(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    documents = publish_organisation_documents(client, engine)
    rules = published_id(publish(client, engine))  # account-use rules published too
    _, token = organisation_member(engine)

    state = me(client, token)
    assert state["organisation_acceptance_required"] == "activation"
    response = send_with_session(client, "GET", "/runs", token)
    assert response.json()["reason"] == ORGANISATION_NOT_ACTIVATED_REASON  # not the rules
    assert accept(client, token, rules).json()["reason"] == ORGANISATION_NOT_ACTIVATED_REASON

    assert activate(client, token, documents).status_code == 201

    state = me(client, token)
    assert state["organisation_acceptance_required"] is None
    assert state["account_rules_acceptance_required"] is True
    response = send_with_session(client, "GET", "/runs", token)
    assert response.json()["reason"] == ACCOUNT_RULES_NOT_ACCEPTED_REASON
    assert accept(client, token, rules).status_code == 201
    assert send_with_session(client, "GET", "/runs", token).status_code == 200


def test_administrators_are_never_refused(engine: Engine, settings: Settings) -> None:
    client = hosted_client(engine, settings)
    administrator = create_user(
        engine,
        role="admin",
        organisation_id=create_organisation(engine, status="pending_activation"),
    )
    token = create_session(engine, administrator.id)

    assert me(client, token)["organisation_acceptance_required"] is None
    assert send_with_session(client, "GET", "/organisation", token).status_code == 200
    assert send_with_session(client, "GET", "/admin/organisations", token).status_code == 200


def test_an_active_organisation_is_not_refused(engine: Engine, settings: Settings) -> None:
    client = hosted_client(engine, settings)
    _, token = organisation_member(engine, status="active")

    assert me(client, token)["organisation_acceptance_required"] is None
    assert organisation_status_code(client, token) == 200


@pytest.mark.parametrize("status", ["pending_activation", "acceptance_renewal_required"])
def test_a_self_hosted_instance_never_refuses_and_has_no_activation(
    client: TestClient, engine: Engine, status: str
) -> None:
    # Self-hosted is the default instance mode. Such a status cannot arise there (organisations
    # are active from creation); even so, nobody is refused for it.
    documents = publish_organisation_documents(client, engine)
    member, token = organisation_member(engine, status=status)

    assert me(client, token)["organisation_acceptance_required"] is None
    assert organisation_status_code(client, token) == 200
    for response in (activation(client, token), activate(client, token, documents)):
        assert response.status_code == 409
        assert response.json()["current_document_version_ids"] == []


def test_on_a_self_hosted_instance_organisations_are_active_from_creation(
    client: TestClient, engine: Engine
) -> None:
    administrator = create_user(engine, role="admin")
    admin_token = create_session(engine, administrator.id)

    created = send_with_session(
        client, "POST", "/admin/organisations", admin_token, json={"name": "Self-hosted buyer"}
    )

    assert created.json()["status"] == "active"
    _, token = organisation_member(engine, organisation_id=created.json()["id"])
    assert activation(client, token).status_code == 409


def test_on_a_hosted_instance_a_new_organisation_waits_for_activation(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    admin_token = create_session(engine, create_user(engine, role="admin").id)

    created = send_with_session(
        client, "POST", "/admin/organisations", admin_token, json={"name": "Hosted buyer"}
    )

    assert created.json()["status"] == "pending_activation"
    _, token = organisation_member(engine, organisation_id=created.json()["id"])
    assert me(client, token)["organisation_acceptance_required"] == "activation"
    assert organisation_status_code(client, token) == 403


def test_the_login_and_invitation_answers_say_that_activation_comes_first(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    pending = create_organisation(engine, status="pending_activation")
    member = create_user(engine, organisation_id=pending)
    invitation = create_invitation(engine, pending)

    login = client.post("/auth/login", json={"email": member.email, "password": member.password})
    joined = client.post(
        "/invitations/accept",
        json={"token": invitation.token, "password": "a long enough password for any setting"},
    )

    assert login.json()["organisation_acceptance_required"] == "activation"
    assert joined.status_code == 200, joined.text
    assert joined.json()["organisation_acceptance_required"] == "activation"


def test_auth_me_says_whether_the_account_use_rules_acceptance_is_a_renewal(
    engine: Engine, settings: Settings
) -> None:
    client = make_client(settings=replace(settings, instance_mode="hosted"), engine=engine)
    first = published_id(publish(client, engine, version="1"))
    _, early = organisation_member(engine, status="active")
    assert me(client, early)["account_rules_renewal"] is False  # nothing accepted yet
    accept(client, early, first)
    assert me(client, early)["account_rules_renewal"] is False  # nothing to accept

    publish(client, engine, version="2", material=True)
    _, newcomer = organisation_member(engine, status="active")

    state = me(client, early)
    assert (state["account_rules_acceptance_required"], state["account_rules_renewal"]) == (
        True,
        True,
    )
    state = me(client, newcomer)
    assert (state["account_rules_acceptance_required"], state["account_rules_renewal"]) == (
        True,
        False,
    )
