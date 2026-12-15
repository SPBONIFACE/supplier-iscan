"""Enforcement and renewal of the account-use rules (#41, criterion "Enforcement and renewal").

Choice for an instance with no published `account_rules` version: there is nothing to accept, and
nobody is refused, so that existing members, test fixtures and the demo keep working until the
owner publishes the rules.
"""

import threading
import uuid
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from app.acceptances.rules import ACCOUNT_RULES_NOT_ACCEPTED, ACCOUNT_RULES_NOT_ACCEPTED_REASON
from app.config import InstanceMode, Settings
from app.models import Acceptance
from tests.auth_support import send_with_session
from tests.documents.support import accept, member_with_token, publish, published_id
from tests.factories import create_invitation, create_organisation, create_session, create_user
from tests.support import BASE_URL, make_client
from tests.test_route_access import access_of, routes_of

REFUSED = {"detail": ACCOUNT_RULES_NOT_ACCEPTED, "reason": ACCOUNT_RULES_NOT_ACCEPTED_REASON}
# The member endpoints reachable before accepting (criterion), besides the public documents; the
# activation endpoints come before the rules (#41 part 2, criterion "Pending state").
EXEMPT = {
    ("GET", "/auth/me"),
    ("POST", "/auth/logout"),
    ("POST", "/me/acceptances"),
    ("GET", "/organisation/activation"),
    ("POST", "/organisation/activation"),
}


def is_deletion(method: str, path: str) -> bool:
    """A deletion operation (#43): reachable while any acceptance is pending (its own tests are
    in tests/deletion). `path` is concrete, as `member_routes` gives it."""
    return path.startswith("/organisation/data-deletion") or (
        method == "DELETE" and path.startswith("/runs/")
    )


def member_routes(client: TestClient) -> Iterator[tuple[str, str]]:
    """Every (method, concrete path) of a member endpoint: organisation-scoped or own-account."""
    for route in routes_of(client.app.routes):  # type: ignore[attr-defined]
        if not isinstance(route.original_route, APIRoute):
            continue
        if access_of(route) not in ("organisation", "own account"):
            continue
        path = str(route.path)
        while "{" in path:
            start = path.index("{")
            path = path[:start] + str(uuid.uuid4()) + path[path.index("}") + 1 :]
        for method in sorted(route.methods or ()):
            yield method, path


def me(client: TestClient, token: str) -> bool:
    response = send_with_session(client, "GET", "/auth/me", token)
    assert response.status_code == 200
    required: bool = response.json()["account_rules_acceptance_required"]
    return required


def organisation_status(client: TestClient, token: str) -> int:
    return send_with_session(client, "GET", "/organisation", token).status_code


def test_with_no_published_rules_nobody_is_refused(client: TestClient, engine: Engine) -> None:
    publish(client, engine, kind="terms")  # another kind asks for nothing
    _, token = member_with_token(engine)

    assert organisation_status(client, token) == 200
    assert me(client, token) is False


def test_every_member_endpoint_refuses_a_member_who_has_not_accepted(
    client: TestClient, engine: Engine
) -> None:
    publish(client, engine, material=False)  # the first version is always to be accepted
    _, token = member_with_token(engine)
    checked = []

    for method, path in member_routes(client):
        if (method, path) in EXEMPT or is_deletion(method, path):
            continue
        response = send_with_session(client, method, path, token, json={})
        assert response.status_code == 403, (method, path, response.status_code)
        assert response.json() == REFUSED, (method, path)
        checked.append(path)

    assert len(checked) >= 25  # a guard against a route table that lists nothing
    assert "/organisation" in checked and "/me/acceptances" in checked


def test_the_exempt_endpoints_stay_reachable_before_accepting(
    client: TestClient, engine: Engine
) -> None:
    rules = published_id(publish(client, engine))
    _, token = member_with_token(engine)

    assert me(client, token) is True
    assert send_with_session(client, "GET", "/documents", token).status_code == 200
    assert send_with_session(client, "GET", f"/documents/{rules}/file", token).status_code == 200
    current = send_with_session(client, "GET", "/documents/account_rules/current?lang=en", token)
    assert current.status_code == 200
    assert accept(client, token, rules).status_code == 201
    assert send_with_session(client, "POST", "/auth/logout", token).status_code == 204


def test_after_accepting_the_member_reaches_the_workspace(
    client: TestClient, engine: Engine
) -> None:
    rules = published_id(publish(client, engine))
    _, token = member_with_token(engine)
    assert organisation_status(client, token) == 403

    accept(client, token, rules)

    assert organisation_status(client, token) == 200
    assert me(client, token) is False


def test_a_material_version_asks_every_member_again_and_a_non_material_one_does_not(
    client: TestClient, engine: Engine
) -> None:
    first = published_id(publish(client, engine, version="1"))
    _, early = member_with_token(engine)
    accept(client, early, first)

    editorial = published_id(publish(client, engine, version="1.1", material=False))
    assert organisation_status(client, early) == 200  # not material: nothing to accept again
    _, newcomer = member_with_token(engine)
    assert organisation_status(client, newcomer) == 403  # a newcomer accepts the current one
    assert accept(client, newcomer, first).status_code == 409  # not the earlier one
    accept(client, newcomer, editorial)
    assert organisation_status(client, newcomer) == 200

    material = published_id(publish(client, engine, version="2", material=True))
    for token in (early, newcomer):
        assert organisation_status(client, token) == 403
        assert me(client, token) is True
        accept(client, token, material)
        assert organisation_status(client, token) == 200
    # Earlier acceptances stay recorded.
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(Acceptance)) == 4


def test_a_material_version_in_another_language_does_not_ask_again(
    client: TestClient, engine: Engine
) -> None:
    english = published_id(publish(client, engine, language="en", version="1"))
    publish(client, engine, language="fr", version="1")
    _, token = member_with_token(engine)
    accept(client, token, english, language="en")

    publish(client, engine, language="fr", version="2", material=True)

    assert organisation_status(client, token) == 200


def test_administrators_are_never_refused(client: TestClient, engine: Engine) -> None:
    publish(client, engine, material=True)
    administrator = create_user(engine, role="admin")
    token = create_session(engine, administrator.id)

    assert organisation_status(client, token) == 200
    assert me(client, token) is False


def test_on_a_hosted_instance_members_are_refused_the_same_way(
    engine: Engine, settings: Settings
) -> None:
    hosted = make_client(settings=replace(settings, instance_mode="hosted"), engine=engine)
    rules = published_id(publish(hosted, engine))
    _, token = member_with_token(engine)

    response = send_with_session(hosted, "GET", "/runs", token)
    assert (response.status_code, response.json()) == (403, REFUSED)
    accept(hosted, token, rules)
    assert send_with_session(hosted, "GET", "/runs", token).status_code == 200


def submit_together(app: Any, token: str, document_version_id: str) -> list[int]:
    """Two acceptances by the same member, released at the same moment from two clients."""
    barrier = threading.Barrier(2)
    statuses: list[int] = []

    def submit() -> None:
        own = TestClient(app, base_url=BASE_URL, raise_server_exceptions=False)
        barrier.wait()
        response = own.post(
            "/me/acceptances",
            json={"document_version_id": document_version_id, "language": "en"},
            headers={"Cookie": f"supplier_iscan_session={token}"},
        )
        statuses.append(response.status_code)

    threads = [threading.Thread(target=submit) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return statuses


def test_two_acceptances_at_the_same_moment_create_one_record(
    client: TestClient, engine: Engine
) -> None:
    rules = published_id(publish(client, engine))
    for _ in range(5):
        member, token = member_with_token(engine)

        statuses = submit_together(client.app, token, rules)

        assert sorted(statuses) == [200, 201]
        with Session(engine) as db:
            count = db.scalar(
                select(func.count()).select_from(Acceptance).where(Acceptance.user_id == member.id)
            )
        assert count == 1


@pytest.mark.parametrize("instance_mode", ["self_hosted", "hosted"])
def test_the_invitation_and_login_answers_say_whether_to_accept(
    engine: Engine, settings: Settings, instance_mode: InstanceMode
) -> None:
    # Self-hosted or hosted, a member accepts the account-use rules once they are published.
    client = make_client(settings=replace(settings, instance_mode=instance_mode), engine=engine)
    publish(client, engine)
    member = create_user(engine)
    invitation = create_invitation(engine, create_organisation(engine))

    login = client.post("/auth/login", json={"email": member.email, "password": member.password})
    joined = client.post(
        "/invitations/accept",
        json={"token": invitation.token, "password": "a long enough password for any setting"},
    )

    assert login.json()["account_rules_acceptance_required"] is True
    assert joined.status_code == 200, joined.text
    assert joined.json()["account_rules_acceptance_required"] is True
