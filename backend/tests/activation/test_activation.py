"""Activation: what the screen reads, and the confirmation (#41, criterion "Confirmation (API)").

Access periods below are arbitrary test values: the real ones are each organisation's
configuration.
"""

import json
import threading
import uuid
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.activation.statement import load_authority_statements
from app.config import ConfigurationError, Settings
from app.db import utc_now
from app.models import Acceptance
from tests.activation.support import (
    ACTIVATION,
    LEGAL_ENTITY,
    STATEMENTS,
    activate,
    activation,
    hosted_client,
    organisation_member,
    organisation_row,
    publish_organisation_documents,
)
from tests.auth_support import send_with_session
from tests.documents.support import admin_token, publish, published_id
from tests.factories import create_session
from tests.support import BASE_URL, make_client

TEST_PERIOD_DAYS = 17  # arbitrary: the period is the organisation's configuration


def acceptances_of(engine: Engine, organisation_id: Any) -> list[Acceptance]:
    with Session(engine) as db:
        return list(
            db.scalars(select(Acceptance).where(Acceptance.organisation_id == organisation_id))
        )


# --- GET /organisation/activation --------------------------------------------------------------


def test_the_screen_lists_the_current_organisation_documents_in_the_chosen_language(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    publish_organisation_documents(client, engine, language="en")  # an earlier set
    terms, data_processing = publish_organisation_documents(client, engine, language="en")
    _, token = organisation_member(engine)

    response = activation(client, token, "en")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "pending_activation"
    assert body["language"] == "en"
    assert [(item["kind"], item["document"]["id"]) for item in body["documents"]] == [
        ("terms", terms),
        ("data_processing", data_processing),
    ]
    assert body["complete"] is True
    assert body["authority_statement"] == STATEMENTS["en"]
    assert body["legal_entity"] is None
    assert body["renewal"] is None


def test_a_document_missing_in_the_language_is_said_never_replaced_by_another_language(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    publish_organisation_documents(client, engine, language="en")
    french_terms = published_id(publish(client, engine, kind="terms", language="fr"))
    _, token = organisation_member(engine)

    body = activation(client, token, "fr").json()

    assert body["complete"] is False
    assert body["documents"][0]["document"]["id"] == french_terms
    assert body["documents"][1] == {"kind": "data_processing", "document": None}
    assert body["authority_statement"] == STATEMENTS["fr"]


def test_the_screen_needs_a_known_language(engine: Engine, settings: Settings) -> None:
    client = hosted_client(engine, settings)
    _, token = organisation_member(engine)

    assert activation(client, token, "de").status_code == 422
    assert send_with_session(client, "GET", ACTIVATION, token).status_code == 422
    assert send_with_session(client, "GET", f"{ACTIVATION}?lang=en", None).status_code == 401


# --- POST /organisation/activation -------------------------------------------------------------


def test_confirming_records_the_acceptance_and_activates_the_organisation(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    documents = publish_organisation_documents(client, engine)
    member, token = organisation_member(engine, access_period_days=TEST_PERIOD_DAYS)

    response = activate(client, token, list(reversed(documents)))  # any order

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["kind"] == "organisation"
    assert body["organisation_id"] == str(member.organisation_id)
    assert body["user_id"] == str(member.id)
    assert body["legal_entity"] == LEGAL_ENTITY
    assert body["authority_statement"] == STATEMENTS["en"]
    assert body["document_version_ids"] == documents  # terms, then data processing
    assert body["language"] == "en"
    [recorded] = acceptances_of(engine, member.organisation_id)
    assert str(recorded.id) == body["id"]
    organisation = organisation_row(engine, member.organisation_id)
    assert organisation.status == "active"
    assert organisation.access_ends_at == recorded.accepted_at + timedelta(days=TEST_PERIOD_DAYS)
    assert send_with_session(client, "GET", "/organisation", token).status_code == 200


def test_with_no_configured_period_the_access_has_no_end(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    documents = publish_organisation_documents(client, engine)
    member, token = organisation_member(engine, access_period_days=None)

    assert activate(client, token, documents).status_code == 201

    assert organisation_row(engine, member.organisation_id).access_ends_at is None


def test_a_later_end_the_administrator_set_while_pending_is_kept(
    engine: Engine, settings: Settings
) -> None:
    # Owner decision, 11 Dec 2026: the later of the administrator's end and activation + period.
    client = hosted_client(engine, settings)
    documents = publish_organisation_documents(client, engine)
    admin_end = utc_now() + timedelta(days=TEST_PERIOD_DAYS * 20)
    member, token = organisation_member(
        engine, access_period_days=TEST_PERIOD_DAYS, access_ends_at=admin_end
    )

    assert activate(client, token, documents).status_code == 201

    assert organisation_row(engine, member.organisation_id).access_ends_at == admin_end


def test_an_earlier_end_the_administrator_set_is_replaced_by_the_period(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    documents = publish_organisation_documents(client, engine)
    admin_end = utc_now() + timedelta(days=1)
    member, token = organisation_member(
        engine, access_period_days=TEST_PERIOD_DAYS, access_ends_at=admin_end
    )

    assert activate(client, token, documents).status_code == 201

    [recorded] = acceptances_of(engine, member.organisation_id)
    ends = organisation_row(engine, member.organisation_id).access_ends_at
    assert ends == recorded.accepted_at + timedelta(days=TEST_PERIOD_DAYS)
    assert ends is not None
    assert ends > admin_end


def test_with_no_configured_period_the_end_the_administrator_set_is_kept(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    documents = publish_organisation_documents(client, engine)
    admin_end = utc_now() + timedelta(days=3)
    member, token = organisation_member(engine, access_period_days=None, access_ends_at=admin_end)

    assert activate(client, token, documents).status_code == 201

    assert organisation_row(engine, member.organisation_id).access_ends_at == admin_end


def test_the_legal_entity_is_recorded_without_its_optional_identifier(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    documents = publish_organisation_documents(client, engine, language="fr")
    _, token = organisation_member(engine)

    response = activate(
        client,
        token,
        documents,
        language="fr",
        legal_entity={"legal_name": "  Acheteur Exemple  ", "country": "be"},
    )

    assert response.status_code == 201, response.text
    assert response.json()["legal_entity"] == {
        "legal_name": "Acheteur Exemple",
        "country": "BE",
        "registration_id": None,
    }
    assert response.json()["authority_statement"] == STATEMENTS["fr"]


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"legal_entity": None}, "legal_entity"),
        ({"legal_entity": {"country": "FR"}}, "legal_name"),
        ({"legal_entity": {"legal_name": "   ", "country": "FR"}}, "legal_name"),
        ({"legal_entity": {"legal_name": "Example"}}, "country"),
        ({"legal_entity": {"legal_name": "Example", "country": "ZZ"}}, "country"),
        ({"legal_entity": {"legal_name": "Example", "country": "France"}}, "country"),
        ({"authority_confirmed": False}, "authority_confirmed"),
        ({"authority_confirmed": "true"}, "authority_confirmed"),
        ({"authority_confirmed": None}, "authority_confirmed"),
        ({"language": "de"}, "language"),
        ({"document_version_ids": []}, "document_version_ids"),
        ({"organisation_id": str(uuid.uuid4())}, "organisation_id"),
    ],
)
def test_a_missing_legal_entity_or_an_unticked_box_answers_422(
    engine: Engine, settings: Settings, change: dict[str, Any], field: str
) -> None:
    client = hosted_client(engine, settings)
    documents = publish_organisation_documents(client, engine)
    member, token = organisation_member(engine)
    body: dict[str, Any] = {
        "legal_entity": LEGAL_ENTITY,
        "language": "en",
        "document_version_ids": documents,
        "authority_confirmed": True,
    }
    for name, value in change.items():
        if value is None:
            body.pop(name)
        else:
            body[name] = value

    response = send_with_session(client, "POST", ACTIVATION, token, json=body)

    assert response.status_code == 422, response.text
    assert field in {error["field"] for error in response.json()["errors"]}
    assert acceptances_of(engine, member.organisation_id) == []
    assert organisation_row(engine, member.organisation_id).status == "pending_activation"


@pytest.mark.parametrize(
    ("legal_entity", "field"),
    [
        ({"legal_name": "Example\u0000Buyer", "country": "FR"}, "legal_name"),
        ({"legal_name": "Example\u0007", "country": "FR"}, "legal_name"),
        ({"legal_name": "Example\nBuyer", "country": "FR"}, "legal_name"),
        ({"legal_name": "Example\tBuyer", "country": "FR"}, "legal_name"),
        ({"legal_name": "\u0000", "country": "FR"}, "legal_name"),
        ({"legal_name": "Example\u007fBuyer", "country": "FR"}, "legal_name"),
        ({"legal_name": "Example\u0085Buyer", "country": "FR"}, "legal_name"),
        (
            {"legal_name": "Example", "country": "FR", "registration_id": "12\u00003"},
            "registration_id",
        ),
        ({"legal_name": "Example", "country": "FR", "registration_id": "12\n3"}, "registration_id"),
        (
            {"legal_name": "Example", "country": "FR", "registration_id": "\u001b[31m"},
            "registration_id",
        ),
    ],
)
def test_a_control_character_in_the_legal_entity_answers_422(
    engine: Engine, settings: Settings, legal_entity: dict[str, Any], field: str
) -> None:
    client = hosted_client(engine, settings)
    documents = publish_organisation_documents(client, engine)
    member, token = organisation_member(engine)

    response = activate(client, token, documents, legal_entity=legal_entity)

    assert response.status_code == 422, response.text
    assert response.json()["errors"] == [
        {"field": field, "message": "Must not contain control characters."}
    ]
    assert acceptances_of(engine, member.organisation_id) == []
    assert organisation_row(engine, member.organisation_id).status == "pending_activation"


def test_surrounding_whitespace_is_trimmed_before_control_characters_are_checked(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    documents = publish_organisation_documents(client, engine)
    _, token = organisation_member(engine)

    response = activate(
        client,
        token,
        documents,
        legal_entity={
            "legal_name": "\t Example Buyer SA\n",
            "country": "FR",
            "registration_id": " 123\r\n",
        },
    )

    assert response.status_code == 201, response.text
    assert response.json()["legal_entity"] == LEGAL_ENTITY


def test_versions_that_are_not_the_current_set_answer_409_with_the_current_ids(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    earlier = publish_organisation_documents(client, engine)
    french = publish_organisation_documents(client, engine, language="fr")
    current = publish_organisation_documents(client, engine)
    rules = published_id(publish(client, engine, kind="account_rules"))
    member, token = organisation_member(engine)

    for submitted in (
        earlier,
        [current[0]],
        [current[0], earlier[1]],
        [*current, rules],
        [current[0], current[0]],
        french,
        [str(uuid.uuid4()), current[1]],
    ):
        response = activate(client, token, submitted)
        assert response.status_code == 409, (submitted, response.text)
        assert response.json()["current_document_version_ids"] == current

    response = activate(client, token, current, language="fr")
    assert (response.status_code, response.json()["current_document_version_ids"]) == (409, french)
    assert acceptances_of(engine, member.organisation_id) == []
    assert organisation_row(engine, member.organisation_id).status == "pending_activation"


def test_a_document_not_published_in_the_language_answers_409(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    terms = published_id(publish(client, engine, kind="terms"))
    _, token = organisation_member(engine)

    response = activate(client, token, [terms])

    assert response.status_code == 409
    assert response.json()["current_document_version_ids"] == [terms]


def test_an_organisation_already_active_answers_409(engine: Engine, settings: Settings) -> None:
    client = hosted_client(engine, settings)
    documents = publish_organisation_documents(client, engine)
    member, token = organisation_member(engine, access_period_days=TEST_PERIOD_DAYS)
    assert activate(client, token, documents).status_code == 201
    ends = organisation_row(engine, member.organisation_id).access_ends_at

    again = activate(client, token, documents)

    assert again.status_code == 409
    assert again.json() == {
        "detail": "This organisation is already active.",
        "current_document_version_ids": [],
    }
    assert len(acceptances_of(engine, member.organisation_id)) == 1
    assert organisation_row(engine, member.organisation_id).access_ends_at == ends


def confirm_together(app: Any, tokens: list[str], documents: list[str]) -> list[int]:
    """Confirmations released at the same moment from separate clients."""
    barrier = threading.Barrier(len(tokens))
    statuses: list[int] = []

    def confirm(token: str) -> None:
        own = TestClient(app, base_url=BASE_URL, raise_server_exceptions=False)
        barrier.wait()
        response = own.post(
            ACTIVATION,
            json={
                "legal_entity": LEGAL_ENTITY,
                "language": "en",
                "document_version_ids": documents,
                "authority_confirmed": True,
            },
            headers={"Cookie": f"supplier_iscan_session={token}"},
        )
        statuses.append(response.status_code)

    threads = [threading.Thread(target=confirm, args=(token,)) for token in tokens]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return statuses


def test_two_confirmations_at_the_same_moment_record_one_acceptance(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    documents = publish_organisation_documents(client, engine)
    for _ in range(5):
        # The representative, from two sessions (only they may confirm the first activation).
        member, token = organisation_member(engine)
        second_session = create_session(engine, member.id)

        statuses = confirm_together(client.app, [token, second_session], documents)

        assert sorted(statuses) == [201, 409]
        assert len(acceptances_of(engine, member.organisation_id)) == 1


def test_a_member_only_ever_activates_their_own_organisation(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    documents = publish_organisation_documents(client, engine)
    member, token = organisation_member(engine)
    other, other_token = organisation_member(engine)

    assert activate(client, token, documents).status_code == 201

    assert organisation_row(engine, other.organisation_id).status == "pending_activation"
    assert acceptances_of(engine, other.organisation_id) == []
    assert activation(client, other_token).json()["status"] == "pending_activation"
    # The other organisation's members do not see this acceptance (404, as an unknown id).
    [recorded] = acceptances_of(engine, member.organisation_id)
    response = send_with_session(client, "GET", f"/me/acceptances/{recorded.id}", other_token)
    assert response.status_code == 403  # their organisation is not active yet
    assert activate(client, other_token, documents).status_code == 201
    response = send_with_session(client, "GET", f"/me/acceptances/{recorded.id}", other_token)
    assert response.status_code == 404


def test_the_acceptance_is_readable_by_the_organisation_and_the_administrator(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    documents = publish_organisation_documents(client, engine)
    member, token = organisation_member(engine)
    created = activate(client, token, documents).json()

    mine = send_with_session(client, "GET", f"/me/acceptances/{created['id']}", token)
    listed = send_with_session(
        client,
        "GET",
        f"/admin/organisations/{member.organisation_id}/acceptances",
        admin_token(engine),
    )

    assert mine.json() == created
    assert listed.json()["acceptances"] == [created]


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
def test_there_is_no_route_to_edit_or_undo_an_activation(
    engine: Engine, settings: Settings, method: str
) -> None:
    client = hosted_client(engine, settings)
    _, token = organisation_member(engine)

    assert send_with_session(client, method, ACTIVATION, token, json={}).status_code == 405


# --- The authority statement content file ------------------------------------------------------


def test_the_statement_comes_from_the_configured_content_file(
    engine: Engine, settings: Settings, tmp_path: Path
) -> None:
    content = tmp_path / "statement.json"
    owner = {"en": "[Placeholder: owner file (en)]", "fr": "[Placeholder: owner file (fr)]"}
    content.write_text(json.dumps(owner), encoding="utf-8")
    hosted = replace(settings, instance_mode="hosted", authority_statement_file=str(content))
    client = make_client(settings=hosted, engine=engine)
    documents = publish_organisation_documents(client, engine)
    _, token = organisation_member(engine)

    assert activation(client, token, "fr").json()["authority_statement"] == owner["fr"]
    assert activate(client, token, documents).json()["authority_statement"] == owner["en"]


@pytest.mark.parametrize(
    "content",
    ["", "{}", '{"en": "[Placeholder]"}', '{"en": "[Placeholder]", "fr": "   "}', "not json"],
)
def test_an_invalid_statement_file_stops_startup(
    settings: Settings, tmp_path: Path, content: str
) -> None:
    path = tmp_path / "statement.json"
    path.write_text(content, encoding="utf-8")
    broken = replace(settings, authority_statement_file=str(path))

    with pytest.raises(ConfigurationError, match="Authority statement file"):
        load_authority_statements(broken)


def test_a_missing_statement_file_stops_startup(settings: Settings, tmp_path: Path) -> None:
    missing = replace(settings, authority_statement_file=str(tmp_path / "missing.json"))

    with pytest.raises(ConfigurationError, match="cannot be read"):
        load_authority_statements(missing)


def test_the_shipped_statement_is_a_marked_placeholder(settings: Settings) -> None:
    statements = load_authority_statements(settings)

    assert statements == STATEMENTS
    assert all(text.startswith("[Placeholder:") for text in statements.values())
