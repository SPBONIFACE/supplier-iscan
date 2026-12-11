"""Renewal of the organisation acceptance (#41, criterion "Renewal", backend part).

Publishing a new `terms` or `data_processing` version flagged `material` puts every organisation
that accepted an earlier version (in that language) in `acceptance_renewal_required`; its members
are refused until a new acceptance is recorded; the access period is unchanged; earlier
acceptances and versions stay readable.
"""

import threading
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.activation.state import RENEWAL_REQUIRED_REASON
from app.config import Settings
from app.models import Acceptance
from tests.activation.support import (
    LEGAL_ENTITY,
    activate,
    activation,
    hosted_client,
    me,
    organisation_member,
    organisation_row,
    publish_organisation_documents,
)
from tests.auth_support import send_with_session
from tests.documents.support import admin_token, publish, published_id
from tests.support import BASE_URL

TEST_PERIOD_DAYS = 23  # arbitrary: the period is the organisation's configuration


def active_organisation(
    client: TestClient, engine: Engine, documents: list[str], language: str = "en"
) -> tuple[Any, str]:
    """A member of an organisation activated on `documents`."""
    member, token = organisation_member(engine, access_period_days=TEST_PERIOD_DAYS)
    response = activate(client, token, documents, language=language)
    assert response.status_code == 201, response.text
    return member, token


def status_of(engine: Engine, member: Any) -> str:
    return organisation_row(engine, member.organisation_id).status


@pytest.mark.parametrize("kind", ["terms", "data_processing"])
def test_a_material_organisation_document_asks_the_organisation_to_accept_again(
    engine: Engine, settings: Settings, kind: str
) -> None:
    client = hosted_client(engine, settings)
    documents = publish_organisation_documents(client, engine)
    member, token = active_organisation(client, engine, documents)
    ends = organisation_row(engine, member.organisation_id).access_ends_at

    published_id(publish(client, engine, kind=kind, material=True))

    assert status_of(engine, member) == "acceptance_renewal_required"
    response = send_with_session(client, "GET", "/runs", token)
    assert (response.status_code, response.json()["reason"]) == (403, RENEWAL_REQUIRED_REASON)
    assert me(client, token)["organisation_acceptance_required"] == "renewal"
    listed = send_with_session(client, "GET", "/admin/organisations", admin_token(engine)).json()
    [row] = [o for o in listed["organisations"] if o["id"] == str(member.organisation_id)]
    assert row["status"] == "acceptance_renewal_required"
    assert organisation_row(engine, member.organisation_id).access_ends_at == ends


def test_a_version_not_flagged_material_asks_nothing(engine: Engine, settings: Settings) -> None:
    client = hosted_client(engine, settings)
    member, _ = active_organisation(client, engine, publish_organisation_documents(client, engine))

    publish_organisation_documents(client, engine, material=False)

    assert status_of(engine, member) == "active"


def test_a_material_version_in_another_language_asks_nothing(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    member, _ = active_organisation(client, engine, publish_organisation_documents(client, engine))

    publish(client, engine, kind="terms", language="fr", material=True)

    assert status_of(engine, member) == "active"


def test_other_documents_and_organisations_not_yet_activated_are_not_affected(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    member, _ = active_organisation(client, engine, publish_organisation_documents(client, engine))
    pending, _ = organisation_member(engine)
    _, untouched = organisation_member(engine, status="active")  # never accepted (no acceptance)

    for kind in ("account_rules", "privacy_notice", "legal_notices"):
        publish(client, engine, kind=kind, material=True)
    assert status_of(engine, member) == "active"

    publish(client, engine, kind="terms", material=True)
    assert status_of(engine, member) == "acceptance_renewal_required"
    assert status_of(engine, pending) == "pending_activation"
    assert me(client, untouched)["organisation_acceptance_required"] is None


def test_the_renewal_screen_prefills_the_legal_entity_and_says_which_documents_changed(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    terms, data_processing = publish_organisation_documents(client, engine)
    _, token = active_organisation(client, engine, [terms, data_processing])
    new_terms = published_id(publish(client, engine, kind="terms", material=True))

    body = activation(client, token).json()

    assert body["status"] == "acceptance_renewal_required"
    assert body["legal_entity"] == LEGAL_ENTITY
    renewal = body["renewal"]
    assert renewal["language"] == "en"
    assert [
        (change["kind"], change["accepted"]["id"], change["current"]["id"])
        for change in renewal["changed"]
    ] == [("terms", terms, new_terms)]
    assert [item["document"]["id"] for item in body["documents"]] == [new_terms, data_processing]


def test_renewing_records_a_new_acceptance_and_keeps_the_access_period_and_history(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    first = publish_organisation_documents(client, engine)
    member, token = active_organisation(client, engine, first)
    ends = organisation_row(engine, member.organisation_id).access_ends_at
    second = publish_organisation_documents(client, engine, material=True)

    assert activate(client, token, first).status_code == 409  # the earlier set is refused
    renewed = activate(
        client, token, second, legal_entity={**LEGAL_ENTITY, "legal_name": "Example Buyer SAS"}
    )

    assert renewed.status_code == 201, renewed.text
    assert status_of(engine, member) == "active"
    assert organisation_row(engine, member.organisation_id).access_ends_at == ends
    with Session(engine) as db:
        recorded = db.scalars(
            select(Acceptance)
            .where(Acceptance.organisation_id == member.organisation_id)
            .order_by(Acceptance.accepted_at)
        ).all()
    assert [[str(i) for i in row.document_version_ids] for row in recorded] == [first, second]
    assert recorded[0].legal_entity == LEGAL_ENTITY  # never edited
    listed = send_with_session(client, "GET", "/me/acceptances", token)
    assert listed.status_code == 200
    assert len(listed.json()["acceptances"]) == 2
    for version_id in first:  # earlier versions stay downloadable
        assert client.get(f"/documents/{version_id}/file").status_code == 200
    assert activation(client, token).json()["renewal"] is None


def test_a_renewal_may_be_made_in_the_other_language(engine: Engine, settings: Settings) -> None:
    client = hosted_client(engine, settings)
    member, token = active_organisation(
        client, engine, publish_organisation_documents(client, engine)
    )
    french = publish_organisation_documents(client, engine, language="fr")
    publish(client, engine, kind="data_processing", material=True)

    assert activate(client, token, french, language="fr").status_code == 201
    assert status_of(engine, member) == "active"
    # Its latest acceptance is now in French: an English material version asks nothing.
    publish(client, engine, kind="terms", material=True)
    assert status_of(engine, member) == "active"
    publish(client, engine, kind="terms", language="fr", material=True)
    assert status_of(engine, member) == "acceptance_renewal_required"


def test_a_publication_waits_for_a_confirmation_in_progress(
    engine: Engine, settings: Settings
) -> None:
    """A confirmation recorded before a material publication is then asked to renew; one made
    after it answers 409: no organisation stays active on a superseded version."""
    client = hosted_client(engine, settings)
    documents = publish_organisation_documents(client, engine)
    before, before_token = organisation_member(engine)
    after, after_token = organisation_member(engine)

    assert activate(client, before_token, documents).status_code == 201
    publish(client, engine, kind="terms", material=True)

    assert status_of(engine, before) == "acceptance_renewal_required"
    assert activate(client, after_token, documents).status_code == 409
    assert status_of(engine, after) == "pending_activation"


def confirm_while_publishing(
    client: TestClient, engine: Engine, token: str, administrator: str, version: str
) -> dict[str, int]:
    """A confirmation on the current set and a material `terms` publication, released together."""
    documents = [
        client.get(f"/documents/{kind}/current?lang=en").json()["id"]
        for kind in ("terms", "data_processing")
    ]
    barrier = threading.Barrier(2)
    results: dict[str, int] = {}

    def confirm() -> None:
        own = TestClient(client.app, base_url=BASE_URL, raise_server_exceptions=False)
        barrier.wait()
        results["confirm"] = activate(own, token, documents).status_code

    def publish_material() -> None:
        own = TestClient(client.app, base_url=BASE_URL, raise_server_exceptions=False)
        barrier.wait()
        response = publish(
            own, engine, kind="terms", version=version, material=True, token=administrator
        )
        results["publish"] = response.status_code

    threads = [threading.Thread(target=confirm), threading.Thread(target=publish_material)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


def test_a_publication_and_a_confirmation_at_the_same_moment_never_leave_a_stale_activation(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    publish_organisation_documents(client, engine)
    administrator = admin_token(engine)
    for round_number in range(8):
        member, token = organisation_member(engine)

        results = confirm_while_publishing(
            client, engine, token, administrator, f"race-{round_number}"
        )

        assert results["publish"] == 201
        status = status_of(engine, member)
        if results["confirm"] == 201:  # recorded first: asked to renew by the publication
            assert status == "acceptance_renewal_required"
        else:  # the publication came first: the set shown was no longer current
            assert (results["confirm"], status) == (409, "pending_activation")
