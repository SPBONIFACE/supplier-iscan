"""Publishing a document version (#41, criterion "Publishing")."""

import hashlib
import threading
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import utc_now
from app.documents.storage import DocumentStorage, StorageUnavailable
from app.models import DocumentVersion
from tests.admin_support import assert_requires_administrator
from tests.auth_support import send_with_session
from tests.documents.support import PUBLISH, admin_token, placeholder, publish
from tests.support import BASE_URL, make_client
from tests.test_route_access import routes_of


def version_count(engine: Engine) -> int:
    with Session(engine) as db:
        return db.scalar(select(func.count()).select_from(DocumentVersion)) or 0


def stored_files(storage_dir: Path) -> list[Path]:
    return sorted(storage_dir.iterdir()) if storage_dir.exists() else []


def test_an_administrator_publishes_a_version_stored_unchanged_with_its_hash(
    client: TestClient, engine: Engine, storage_dir: Path
) -> None:
    content = placeholder("account_rules", "en")
    before = utc_now()

    response = publish(
        client, engine, version="1.0", material=True, content=content, file_name="rules.txt"
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert {key: body[key] for key in ("kind", "language", "version", "material", "current")} == {
        "kind": "account_rules",
        "language": "en",
        "version": "1.0",
        "material": True,
        "current": True,
    }
    assert body["content_hash"] == hashlib.sha256(content).hexdigest()
    assert body["size_bytes"] == len(content)
    assert body["file_name"] == "rules.txt"
    assert body["media_type"] == "text/plain"
    published_at = datetime.fromisoformat(body["published_at"])
    assert before - timedelta(seconds=5) <= published_at <= utc_now()
    # Outside the database row: one file in the configured folder, the exact bytes.
    (stored,) = stored_files(storage_dir)
    assert stored.read_bytes() == content
    with Session(engine) as db:
        row = db.scalar(select(DocumentVersion))
        assert row is not None and row.storage_key == stored.name
        assert not hasattr(row, "content")  # the row holds no file content


@pytest.mark.parametrize(
    "kind", ["terms", "data_processing", "account_rules", "privacy_notice", "legal_notices"]
)
@pytest.mark.parametrize("language", ["en", "fr"])
def test_every_kind_and_language_can_be_published(
    client: TestClient, engine: Engine, kind: str, language: str
) -> None:
    assert publish(client, engine, kind=kind, language=language).status_code == 201


def test_a_stored_file_is_never_overwritten(storage_dir: Path) -> None:
    storage = DocumentStorage(str(storage_dir))
    key = "0" * 32
    storage.create(key, b"first")

    with pytest.raises(StorageUnavailable):
        storage.create(key, b"second")

    assert (storage_dir / key).read_bytes() == b"first"
    assert not (storage_dir / key).stat().st_mode & 0o222  # created read-only


def test_publishing_an_existing_kind_language_and_version_answers_409(
    client: TestClient, engine: Engine, storage_dir: Path
) -> None:
    assert publish(client, engine, version="2026-1").status_code == 201

    again = publish(client, engine, version="2026-1", content=b"[Placeholder: other file]")

    assert again.status_code == 409
    assert again.json() == {
        "detail": "This version of this document is already published in this language."
    }
    assert version_count(engine) == 1
    assert len(stored_files(storage_dir)) == 1  # nothing written for the refused one
    # The same label in another language or for another kind is another version.
    assert publish(client, engine, version="2026-1", language="fr").status_code == 201
    assert publish(client, engine, version="2026-1", kind="terms").status_code == 201


@pytest.mark.parametrize(
    ("override", "field"),
    [
        ({"kind": "cookies"}, "kind"),
        ({"language": "de"}, "language"),
        ({"content": b""}, "file"),
        ({"material": "maybe"}, "material"),
        ({"version": " "}, "version"),
        ({"version": "x" * 41}, "version"),
    ],
)
def test_an_unknown_kind_or_language_or_an_empty_file_answers_422(
    client: TestClient, engine: Engine, storage_dir: Path, override: dict[str, object], field: str
) -> None:
    response = publish(client, engine, **override)  # type: ignore[arg-type]

    assert response.status_code == 422, response.text
    assert response.json()["errors"][0]["field"] == field
    assert version_count(engine) == 0
    assert stored_files(storage_dir) == []


FIELDS = {"kind": "terms", "language": "en", "version": "1", "material": "false"}
FILE = ("a.txt", b"[Placeholder: terms, to be supplied by the owner]", "text/plain")


@pytest.mark.parametrize(
    ("fields", "with_file", "error_field"),
    [
        (FIELDS, False, "file"),
        ({key: value for key, value in FIELDS.items() if key != "version"}, True, "version"),
        ({key: value for key, value in FIELDS.items() if key != "kind"}, True, "kind"),
        ({**FIELDS, "extra": "1"}, True, "body"),
    ],
)
def test_a_missing_or_unknown_field_answers_422(
    client: TestClient,
    engine: Engine,
    fields: dict[str, str],
    with_file: bool,
    error_field: str,
) -> None:
    # Every field as a multipart part (no file name), so that the body is multipart either way.
    parts: dict[str, tuple[str | None, bytes] | tuple[str, bytes, str]] = {
        name: (None, value.encode()) for name, value in fields.items()
    }
    if with_file:
        parts["file"] = FILE

    response = send_with_session(client, "POST", PUBLISH, admin_token(engine), files=parts)

    assert response.status_code == 422, response.text
    assert response.json()["errors"][0]["field"] == error_field
    assert version_count(engine) == 0


def test_a_body_that_is_not_multipart_answers_422(client: TestClient, engine: Engine) -> None:
    response = send_with_session(
        client, "POST", PUBLISH, admin_token(engine), json={"kind": "terms"}
    )

    assert response.status_code == 422
    assert response.json()["errors"] == [
        {"field": "body", "message": "The request body must be multipart/form-data."}
    ]


def test_publishing_is_for_administrators_only(client: TestClient, engine: Engine) -> None:
    assert_requires_administrator(
        client,
        engine,
        "POST",
        PUBLISH,
        data={"kind": "terms", "language": "en", "version": "1", "material": "false"},
        files={"file": ("a.txt", placeholder("terms", "en"), "text/plain")},
    )
    # The administrator's call above published; the refused ones published nothing.
    assert version_count(engine) == 1


def test_a_file_above_the_configured_maximum_answers_413(
    engine: Engine, settings: Settings, storage_dir: Path
) -> None:
    small = make_client(settings=replace(settings, document_max_bytes=16), engine=engine)

    response = publish(small, engine, content=b"[Placeholder]" + b"x" * 100)

    assert response.status_code == 413
    assert response.json() == {"detail": "The file is too large."}
    assert version_count(engine) == 0 and stored_files(storage_dir) == []


def test_without_a_storage_folder_nothing_is_published(engine: Engine, settings: Settings) -> None:
    unconfigured = make_client(settings=replace(settings, document_storage_dir=None), engine=engine)

    response = publish(unconfigured, engine)

    assert response.status_code == 503
    assert response.json() == {"detail": "Document storage is not available on this instance."}
    assert version_count(engine) == 0


def publish_together(client: TestClient, engine: Engine, version: str) -> list[int]:
    tokens = [admin_token(engine), admin_token(engine)]
    barrier = threading.Barrier(2)
    statuses: list[int] = []

    def submit(token: str) -> None:
        own = TestClient(client.app, base_url=BASE_URL, raise_server_exceptions=False)
        barrier.wait()
        statuses.append(publish(own, engine, version=version, token=token).status_code)

    threads = [threading.Thread(target=submit, args=(token,)) for token in tokens]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return statuses


def test_two_publications_of_one_version_at_the_same_moment_keep_one(
    client: TestClient, engine: Engine, storage_dir: Path
) -> None:
    for round_number in range(3):
        statuses = publish_together(client, engine, version=f"race-{round_number}")

        assert sorted(statuses) == [201, 409]
    assert version_count(engine) == 3
    with Session(engine) as db:
        keys = set(db.scalars(select(DocumentVersion.storage_key)))
    # The refused publication left no file behind.
    assert {path.name for path in stored_files(storage_dir)} == keys


def test_there_is_no_route_to_edit_or_delete_a_version(client: TestClient, engine: Engine) -> None:
    document_routes = {
        (method, route.path)
        for route in routes_of(client.app.routes)  # type: ignore[attr-defined]
        if isinstance(route.original_route, APIRoute) and "document" in str(route.path)
        for method in route.methods or ()
    }

    assert document_routes == {
        ("POST", "/admin/document-versions"),
        ("GET", "/documents"),
        ("GET", "/documents/{id}/file"),
        ("GET", "/documents/{kind}/current"),
    }
    version_id = publish(client, engine).json()["id"]
    token = admin_token(engine)
    for method in ("PUT", "PATCH", "DELETE"):
        for path in (f"/documents/{version_id}", f"{PUBLISH}/{version_id}", PUBLISH):
            response = send_with_session(client, method, path, token)
            assert response.status_code in (404, 405), (method, path)
    assert version_count(engine) == 1
