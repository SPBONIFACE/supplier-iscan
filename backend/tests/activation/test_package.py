"""The accepted package (#41, criterion "Accepted package"): one ZIP archive with the exact accepted
files and `acceptance.json`, for the administrator only, 409 before activation."""

import hashlib
import io
import json
import uuid
import zipfile
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.config import Settings
from tests.activation.support import (
    LEGAL_ENTITY,
    STATEMENTS,
    activate,
    hosted_client,
    organisation_member,
    publish_organisation_documents,
)
from tests.auth_support import send_with_session
from tests.documents.support import admin_token, publish, published_id


def package_path(organisation_id: Any) -> str:
    return f"/admin/organisations/{organisation_id}/acceptance-package"


def download(client: TestClient, engine: Engine, organisation_id: Any) -> Any:
    return send_with_session(client, "GET", package_path(organisation_id), admin_token(engine))


def activated(client: TestClient, engine: Engine, documents: list[str]) -> tuple[Any, str, Any]:
    member, token = organisation_member(engine)
    response = activate(client, token, documents)
    assert response.status_code == 201, response.text
    return member, token, response.json()


def test_the_package_holds_the_exact_accepted_files_and_the_acceptance(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    terms = published_id(
        publish(
            client, engine, kind="terms", file_name="Terms v1.PDF", content=b"%PDF-[Placeholder]"
        )
    )
    data_processing = published_id(publish(client, engine, kind="data_processing"))
    member, _, acceptance = activated(client, engine, [terms, data_processing])
    versions = {item["id"]: item for item in client.get("/documents").json()["documents"]}

    response = download(client, engine, member.organisation_id)

    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["content-disposition"] == (
        f'attachment; filename="acceptance-package-{acceptance["id"]}.zip"'
    )
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    assert archive.testzip() is None
    assert archive.namelist() == ["terms.en.pdf", "data_processing.en.txt", "acceptance.json"]
    manifest = json.loads(archive.read("acceptance.json"))
    for entry in manifest["documents"]:
        content = archive.read(entry["path"])
        assert hashlib.sha256(content).hexdigest() == versions[entry["id"]]["content_hash"]
        assert content == client.get(f"/documents/{entry['id']}/file").content
    assert [entry["id"] for entry in manifest["documents"]] == [terms, data_processing]
    recorded = manifest["acceptance"]
    assert {name: recorded[name] for name in acceptance if name != "accepted_at"} == {
        name: value for name, value in acceptance.items() if name != "accepted_at"
    }
    assert recorded["legal_entity"] == LEGAL_ENTITY
    assert recorded["authority_statement"] == STATEMENTS["en"]
    assert recorded["kind"] == "organisation"
    assert recorded["user_id"] == str(member.id)
    # The same acceptance always gives the same archive.
    assert download(client, engine, member.organisation_id).content == response.content


def test_the_package_is_for_the_administrator_only(engine: Engine, settings: Settings) -> None:
    client = hosted_client(engine, settings)
    member, token, _ = activated(client, engine, publish_organisation_documents(client, engine))

    as_member = send_with_session(client, "GET", package_path(member.organisation_id), token)
    anonymous = send_with_session(client, "GET", package_path(member.organisation_id), None)

    assert as_member.status_code == 403
    assert as_member.json() == {"detail": "Administrator access required."}
    assert anonymous.status_code == 401


def test_an_organisation_not_yet_activated_answers_409(engine: Engine, settings: Settings) -> None:
    client = hosted_client(engine, settings)
    publish_organisation_documents(client, engine)
    member, _ = organisation_member(engine)

    response = download(client, engine, member.organisation_id)

    assert response.status_code == 409
    assert response.json() == {"detail": "This organisation has not been activated yet."}


@pytest.mark.parametrize("organisation_id", [uuid.uuid4(), "not-a-uuid"])
def test_an_unknown_organisation_answers_404(
    engine: Engine, settings: Settings, organisation_id: Any
) -> None:
    client = hosted_client(engine, settings)

    assert download(client, engine, organisation_id).status_code == 404


def test_after_a_renewal_the_package_is_the_latest_acceptance(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    member, token, first = activated(client, engine, publish_organisation_documents(client, engine))
    second_documents = publish_organisation_documents(client, engine, material=True)

    # While renewal is required, the package of the earlier acceptance stays available.
    pending = zipfile.ZipFile(io.BytesIO(download(client, engine, member.organisation_id).content))
    assert json.loads(pending.read("acceptance.json"))["acceptance"]["id"] == first["id"]

    second = activate(client, token, second_documents).json()
    archive = zipfile.ZipFile(io.BytesIO(download(client, engine, member.organisation_id).content))
    manifest = json.loads(archive.read("acceptance.json"))
    assert manifest["acceptance"]["id"] == second["id"]
    assert [entry["id"] for entry in manifest["documents"]] == second_documents


def test_a_stored_file_that_changed_is_never_packaged(engine: Engine, settings: Settings) -> None:
    client = hosted_client(engine, settings)
    member, _, _ = activated(client, engine, publish_organisation_documents(client, engine))
    # Damage outside the application: the immutability trigger has to be switched off for it.
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE document_contents DISABLE TRIGGER USER"))
        connection.execute(
            text("UPDATE document_contents SET content = :altered"),
            {"altered": b"[Placeholder: altered]"},
        )
        connection.execute(text("ALTER TABLE document_contents ENABLE TRIGGER USER"))

    response = download(client, engine, member.organisation_id)

    assert response.status_code == 503
    assert b"altered" not in response.content
