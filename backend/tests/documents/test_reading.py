"""Reading the published documents, public and without a session (#41, criterion "Reading")."""

import hashlib
import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from tests.documents.support import placeholder, publish, published_id


def test_the_list_is_public_and_empty_when_nothing_is_published(client: TestClient) -> None:
    response = client.get("/documents")

    assert response.status_code == 200
    assert response.json() == {"documents": []}


def test_the_list_holds_every_version_newest_first_per_kind_and_language_with_current(
    client: TestClient, engine: Engine
) -> None:
    rules_1 = published_id(publish(client, engine, version="1"))
    rules_2 = published_id(publish(client, engine, version="2", material=True))
    rules_fr = published_id(publish(client, engine, version="1", language="fr"))
    terms = published_id(publish(client, engine, kind="terms", version="1"))
    client.cookies.clear()

    response = client.get("/documents")  # no session

    assert response.status_code == 200
    listed = [
        (item["id"], item["kind"], item["language"], item["current"])
        for item in response.json()["documents"]
    ]
    assert listed == [
        (rules_2, "account_rules", "en", True),
        (rules_1, "account_rules", "en", False),
        (rules_fr, "account_rules", "fr", True),
        (terms, "terms", "en", True),
    ]


def test_a_file_is_returned_exactly_as_stored(client: TestClient, engine: Engine) -> None:
    # Random bytes, line breaks and the multipart dash sequence included, not only text.
    content = b"%PDF-1.7\r\n--\r\n\r\n" + os.urandom(4096) + b"\r\n\n\r"
    published = publish(
        client,
        engine,
        kind="terms",
        content=content,
        file_name="terms.pdf",
        media_type="application/pdf",
    ).json()
    client.cookies.clear()

    response = client.get(f"/documents/{published['id']}/file")

    assert response.status_code == 200
    assert response.content == content
    assert hashlib.sha256(response.content).hexdigest() == published["content_hash"]
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"].startswith('attachment; filename="terms.pdf"')
    assert response.headers["x-content-type-options"] == "nosniff"


def test_earlier_versions_stay_downloadable(client: TestClient, engine: Engine) -> None:
    first = publish(client, engine, version="1", content=placeholder("account_rules", "en")).json()
    publish(client, engine, version="2", material=True, content=b"[Placeholder: version 2]")

    response = client.get(f"/documents/{first['id']}/file")

    assert response.status_code == 200
    assert hashlib.sha256(response.content).hexdigest() == first["content_hash"]
    assert response.content == placeholder("account_rules", "en")


def test_a_file_name_outside_ascii_is_kept_for_the_download(
    client: TestClient, engine: Engine
) -> None:
    published = publish(client, engine, file_name="../règles d'utilisation.txt").json()

    assert published["file_name"] == "règles d'utilisation.txt"  # no folder part
    disposition = client.get(f"/documents/{published['id']}/file").headers["content-disposition"]
    assert disposition == (
        'attachment; filename="r_gles d\'utilisation.txt"; '
        "filename*=UTF-8''r%C3%A8gles%20d%27utilisation.txt"
    )


@pytest.mark.parametrize("raw_name", ["..", ".", "folder/..", " .. "])
def test_a_folder_name_is_never_the_download_name(
    client: TestClient, engine: Engine, raw_name: str
) -> None:
    published = publish(client, engine, file_name=raw_name).json()

    assert published["file_name"] == "document"
    disposition = client.get(f"/documents/{published['id']}/file").headers["content-disposition"]
    assert disposition.startswith('attachment; filename="document"')


@pytest.mark.parametrize("raw_id", ["00000000-0000-4000-8000-000000000000", "not-a-uuid"])
def test_an_unknown_file_answers_404(client: TestClient, raw_id: str) -> None:
    response = client.get(f"/documents/{raw_id}/file")

    assert response.status_code == 404
    assert response.json() == {"detail": "Not found."}


def test_a_stored_file_that_changed_is_never_served(client: TestClient, engine: Engine) -> None:
    published = publish(client, engine).json()
    # Damage outside the application: the immutability trigger has to be switched off for it.
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE document_contents DISABLE TRIGGER USER"))
        connection.execute(
            text("UPDATE document_contents SET content = :altered"),
            {"altered": b"[Placeholder: altered]"},
        )
        connection.execute(text("ALTER TABLE document_contents ENABLE TRIGGER USER"))

    response = client.get(f"/documents/{published['id']}/file")

    assert response.status_code == 503
    assert b"altered" not in response.content


def test_a_version_without_its_stored_file_is_never_served(
    client: TestClient, engine: Engine
) -> None:
    published = publish(client, engine).json()
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE document_contents DISABLE TRIGGER USER"))
        connection.execute(text("DELETE FROM document_contents"))
        connection.execute(text("ALTER TABLE document_contents ENABLE TRIGGER USER"))

    response = client.get(f"/documents/{published['id']}/file")

    assert response.status_code == 503
    assert response.json() == {
        "detail": "The service is temporarily unavailable. Please try again in a few minutes."
    }


def test_the_current_version_in_a_language(client: TestClient, engine: Engine) -> None:
    publish(client, engine, version="1")
    newest = published_id(publish(client, engine, version="1.1", material=False))
    client.cookies.clear()

    response = client.get("/documents/account_rules/current", params={"lang": "en"})

    assert response.status_code == 200
    assert response.json()["id"] == newest
    assert response.json()["current"] is True


def test_a_kind_with_no_version_in_the_language_answers_404_never_another_language(
    client: TestClient, engine: Engine
) -> None:
    publish(client, engine, language="en")

    response = client.get("/documents/account_rules/current", params={"lang": "fr"})

    assert response.status_code == 404
    assert response.json() == {"detail": "This document is not published in this language."}
    nothing = client.get("/documents/privacy_notice/current", params={"lang": "en"})
    assert nothing.status_code == 404


@pytest.mark.parametrize(
    ("path", "params"),
    [
        ("/documents/cookies/current", {"lang": "en"}),
        ("/documents/account_rules/current", {"lang": "de"}),
        ("/documents/account_rules/current", {}),
    ],
)
def test_an_unknown_kind_or_language_answers_422(
    client: TestClient, path: str, params: dict[str, str]
) -> None:
    assert client.get(path, params=params).status_code == 422
