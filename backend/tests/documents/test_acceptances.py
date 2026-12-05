"""Member acceptance of the account-use rules, through the API (#41, criterion "Member acceptance
(API)")."""

import uuid
from datetime import datetime

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Acceptance
from tests.admin_support import assert_requires_administrator
from tests.auth_support import assert_requires_session, send_with_session
from tests.documents.support import accept, admin_token, member_with_token, publish, published_id
from tests.factories import create_organisation, create_session, create_user
from tests.test_route_access import routes_of


def acceptance_count(engine: Engine) -> int:
    with Session(engine) as db:
        return db.scalar(select(func.count()).select_from(Acceptance)) or 0


def test_a_member_accepts_the_current_rules(client: TestClient, engine: Engine) -> None:
    rules = published_id(publish(client, engine, language="fr"))
    member, token = member_with_token(engine)

    response = accept(client, token, rules, language="fr")

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["kind"] == "account_rules"
    assert body["user_id"] == str(member.id)
    assert body["organisation_id"] == str(member.organisation_id)
    assert body["document_version_ids"] == [rules]
    assert body["language"] == "fr"
    assert datetime.fromisoformat(body["accepted_at"])
    with Session(engine) as db:
        row = db.scalar(select(Acceptance))
        assert row is not None
        assert (row.user_id, row.organisation_id, row.document_version_ids) == (
            member.id,
            member.organisation_id,
            [uuid.UUID(rules)],
        )


def test_an_earlier_version_answers_409_with_the_current_id(
    client: TestClient, engine: Engine
) -> None:
    earlier = published_id(publish(client, engine, version="1"))
    current = published_id(publish(client, engine, version="2", material=True))
    _, token = member_with_token(engine)

    response = accept(client, token, earlier)

    assert response.status_code == 409
    assert response.json() == {
        "detail": "This is not the current version of the account-use rules.",
        "current_document_version_id": current,
    }
    assert acceptance_count(engine) == 0


def test_a_version_that_is_not_the_current_rules_in_the_chosen_language_answers_409(
    client: TestClient, engine: Engine
) -> None:
    english = published_id(publish(client, engine, language="en"))
    french = published_id(publish(client, engine, language="fr"))
    terms = published_id(publish(client, engine, kind="terms", language="en"))
    _, token = member_with_token(engine)

    for version_id, language, current in (
        (str(uuid.uuid4()), "en", english),  # unknown
        (french, "en", english),  # another language's version
        (english, "fr", french),
        (terms, "en", english),  # another kind
    ):
        response = accept(client, token, version_id, language=language)
        assert response.status_code == 409, (version_id, language)
        assert response.json()["current_document_version_id"] == current

    assert acceptance_count(engine) == 0


def test_with_no_rules_in_the_language_the_current_id_is_null(
    client: TestClient, engine: Engine
) -> None:
    english = published_id(publish(client, engine, language="en"))
    _, token = member_with_token(engine)

    response = accept(client, token, english, language="fr")

    assert response.status_code == 409
    assert response.json()["current_document_version_id"] is None


@pytest.mark.parametrize(
    "body",
    [{}, {"document_version_id": "x", "language": "en"}, {"language": "de"}],
)
def test_an_invalid_body_answers_422(
    client: TestClient, engine: Engine, body: dict[str, str]
) -> None:
    _, token = member_with_token(engine)

    response = send_with_session(client, "POST", "/me/acceptances", token, json=body)

    assert response.status_code == 422


def test_accepting_the_same_version_again_creates_nothing(
    client: TestClient, engine: Engine
) -> None:
    rules = published_id(publish(client, engine))
    _, token = member_with_token(engine)

    first = accept(client, token, rules)
    second = accept(client, token, rules)

    assert (first.status_code, second.status_code) == (201, 200)
    assert first.json() == second.json()
    assert acceptance_count(engine) == 1


def test_the_database_holds_one_account_rules_acceptance_per_user_and_version(
    client: TestClient, engine: Engine
) -> None:
    rules = uuid.UUID(published_id(publish(client, engine)))
    member = create_user(engine)

    def record() -> None:
        with Session(engine) as db:
            db.add(
                Acceptance(
                    organisation_id=member.organisation_id,
                    user_id=member.id,
                    kind="account_rules",
                    document_version_ids=[rules],
                    language="en",
                )
            )
            db.commit()

    record()
    with pytest.raises(IntegrityError):
        record()


def test_acceptances_are_never_edited_or_deleted_through_the_api(
    client: TestClient, engine: Engine
) -> None:
    acceptance_routes = {
        (method, route.path)
        for route in routes_of(client.app.routes)  # type: ignore[attr-defined]
        if isinstance(route.original_route, APIRoute) and "acceptances" in str(route.path)
        for method in route.methods or ()
    }
    assert acceptance_routes == {
        ("POST", "/me/acceptances"),
        ("GET", "/me/acceptances"),
        ("GET", "/me/acceptances/{id}"),
        ("GET", "/admin/organisations/{id}/acceptances"),
    }

    rules = published_id(publish(client, engine))
    member, token = member_with_token(engine)
    acceptance_id = accept(client, token, rules).json()["id"]
    admin = admin_token(engine)
    for session in (token, admin):
        for method in ("PUT", "PATCH", "DELETE"):
            for path in (f"/me/acceptances/{acceptance_id}", "/me/acceptances"):
                response = send_with_session(client, method, path, session, json={})
                assert response.status_code == 405, (method, path)
    assert acceptance_count(engine) == 1


def test_the_organisation_members_read_its_acceptances_and_not_another_ones(
    client: TestClient, engine: Engine
) -> None:
    rules = published_id(publish(client, engine))
    organisation = create_organisation(engine, name="Buyer A")
    other_organisation = create_organisation(engine, name="Buyer B")
    alice, alice_token = member_with_token(engine, organisation_id=organisation)
    _, colleague_token = member_with_token(engine, organisation_id=organisation)
    _, outsider_token = member_with_token(engine, organisation_id=other_organisation)
    mine = accept(client, alice_token, rules).json()["id"]
    accept(client, colleague_token, rules)
    theirs = accept(client, outsider_token, rules).json()["id"]

    listed = send_with_session(client, "GET", "/me/acceptances", alice_token).json()
    one = send_with_session(client, "GET", f"/me/acceptances/{mine}", colleague_token)
    other = send_with_session(client, "GET", f"/me/acceptances/{theirs}", alice_token)
    unknown = send_with_session(client, "GET", f"/me/acceptances/{uuid.uuid4()}", alice_token)

    assert len(listed["acceptances"]) == 2
    assert theirs not in {item["id"] for item in listed["acceptances"]}
    assert all(item["organisation_id"] == str(organisation) for item in listed["acceptances"])
    assert one.status_code == 200 and one.json()["user_id"] == str(alice.id)
    assert other.status_code == 404 and other.json() == unknown.json() == {"detail": "Not found."}


def test_the_administrator_reads_an_organisations_acceptances(
    client: TestClient, engine: Engine
) -> None:
    rules = published_id(publish(client, engine))
    member, token = member_with_token(engine)
    accepted = accept(client, token, rules).json()
    path = f"/admin/organisations/{member.organisation_id}/acceptances"

    response = send_with_session(client, "GET", path, admin_token(engine))
    unknown = send_with_session(
        client, "GET", f"/admin/organisations/{uuid.uuid4()}/acceptances", admin_token(engine)
    )

    assert response.status_code == 200
    assert response.json() == {"acceptances": [accepted]}
    assert unknown.status_code == 404
    assert_requires_administrator(client, engine, "GET", path)


def test_the_acceptance_routes_require_a_session(client: TestClient, engine: Engine) -> None:
    rules = published_id(publish(client, engine))
    assert_requires_session(
        client,
        engine,
        "POST",
        "/me/acceptances",
        json={"document_version_id": rules, "language": "en"},
    )
    member = create_user(engine)
    accept(client, create_session(engine, member.id), rules)
    assert_requires_session(client, engine, "GET", "/me/acceptances", user=member)
    assert_requires_session(client, engine, "GET", f"/me/acceptances/{uuid.uuid4()}", user=member)
