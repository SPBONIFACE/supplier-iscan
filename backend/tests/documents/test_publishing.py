"""Publishing a document version (#41, criterion "Publishing")."""

import asyncio
import hashlib
import threading
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import utc_now
from app.documents.upload import parse_form
from app.models import DocumentContent, DocumentVersion
from tests.admin_support import assert_requires_administrator
from tests.auth_support import send_with_session
from tests.documents.support import PUBLISH, admin_token, placeholder, publish, published_id
from tests.support import BASE_URL, make_client
from tests.test_route_access import routes_of


def version_count(engine: Engine) -> int:
    with Session(engine) as db:
        return db.scalar(select(func.count()).select_from(DocumentVersion)) or 0


def stored_contents(engine: Engine) -> dict[str, bytes]:
    """Every stored content, by version id."""
    with Session(engine) as db:
        rows = db.execute(select(DocumentContent.document_version_id, DocumentContent.content))
        return {str(version_id): bytes(content) for version_id, content in rows}


def test_an_administrator_publishes_a_version_stored_unchanged_with_its_hash(
    client: TestClient, engine: Engine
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
    # Outside the version row: one stored content in its own table, the exact bytes.
    assert stored_contents(engine) == {body["id"]: content}
    with Session(engine) as db:
        row = db.scalar(select(DocumentVersion))
        assert row is not None
        assert not hasattr(row, "content")  # the version row holds no file content


@pytest.mark.parametrize(
    "kind", ["terms", "data_processing", "account_rules", "privacy_notice", "legal_notices"]
)
@pytest.mark.parametrize("language", ["en", "fr"])
def test_every_kind_and_language_can_be_published(
    client: TestClient, engine: Engine, kind: str, language: str
) -> None:
    assert publish(client, engine, kind=kind, language=language).status_code == 201


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE document_contents SET content = '\\x00'::bytea",
        "DELETE FROM document_contents",
        "INSERT INTO document_contents (document_version_id, content) "
        "SELECT document_version_id, '\\x00'::bytea FROM document_contents",
    ],
)
def test_a_stored_file_is_never_overwritten_or_deleted(
    client: TestClient, engine: Engine, statement: str
) -> None:
    content = placeholder("terms", "en")
    version_id = published_id(publish(client, engine, kind="terms", content=content))

    # Not even by a statement on the database: the table refuses it (trigger, primary key).
    with pytest.raises(DBAPIError), engine.begin() as connection:
        connection.execute(text(statement))

    assert stored_contents(engine) == {version_id: content}


def test_publishing_an_existing_kind_language_and_version_answers_409(
    client: TestClient, engine: Engine
) -> None:
    first = published_id(publish(client, engine, version="2026-1"))

    again = publish(client, engine, version="2026-1", content=b"[Placeholder: other file]")

    assert again.status_code == 409
    assert again.json() == {
        "detail": "This version of this document is already published in this language."
    }
    assert version_count(engine) == 1
    # Nothing written for the refused one, the stored one unchanged.
    assert stored_contents(engine) == {first: placeholder("account_rules", "en")}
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
    client: TestClient, engine: Engine, override: dict[str, object], field: str
) -> None:
    response = publish(client, engine, **override)  # type: ignore[arg-type]

    assert response.status_code == 422, response.text
    assert response.json()["errors"][0]["field"] == field
    assert version_count(engine) == 0
    assert stored_contents(engine) == {}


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


FIELD_PARTS: list[tuple[str, Any]] = [
    (name, (None, value.encode())) for name, value in FIELDS.items()
]


@pytest.mark.parametrize(
    "extra",
    [
        # Two kinds: never "the first one wins".
        [("kind", (None, b"account_rules")), ("file", FILE)],
        # Two files.
        [("file", FILE), ("file", FILE)],
    ],
)
def test_a_repeated_field_answers_422(
    client: TestClient, engine: Engine, extra: list[tuple[str, Any]]
) -> None:
    parts = FIELD_PARTS + extra

    response = send_with_session(client, "POST", PUBLISH, admin_token(engine), files=parts)

    assert response.status_code == 422, response.text
    assert response.json()["errors"] == [
        {"field": "body", "message": "A field of the form is sent more than once."}
    ]
    assert version_count(engine) == 0


def form_body(parts: list[bytes], boundary: str = "b0undary") -> tuple[bytes, dict[str, str]]:
    """A raw multipart body made of `parts` (each its headers, a blank line and its content)."""
    body = b"".join(b"--" + boundary.encode() + b"\r\n" + part + b"\r\n" for part in parts)
    body += b"--" + boundary.encode() + b"--\r\n"
    return body, {"content-type": f"multipart/form-data; boundary={boundary}"}


def field_part(name: str, value: str) -> bytes:
    return f'Content-Disposition: form-data; name="{name}"\r\n\r\n{value}'.encode()


def test_a_form_with_too_many_parts_answers_422(client: TestClient, engine: Engine) -> None:
    parts = [field_part(name, value) for name, value in FIELDS.items()]
    parts += [field_part("padding", "x")] * 20
    body, headers = form_body(parts)

    response = send_with_session(
        client, "POST", PUBLISH, admin_token(engine), content=body, headers=headers
    )

    assert response.status_code == 422, response.text
    assert response.json()["errors"] == [
        {"field": "body", "message": "The form has too many parts."}
    ]
    assert version_count(engine) == 0


def test_a_part_with_oversized_headers_answers_422(client: TestClient, engine: Engine) -> None:
    parameters = "".join(f"; p{index}=v" for index in range(5000))
    oversized = f'Content-Disposition: form-data; name="kind"{parameters}\r\n\r\nterms'.encode()
    body, headers = form_body([oversized])

    response = send_with_session(
        client, "POST", PUBLISH, admin_token(engine), content=body, headers=headers
    )

    assert response.status_code == 422, response.text
    assert response.json()["errors"] == [
        {"field": "body", "message": "A part of the form has headers that are too large."}
    ]


def test_the_form_is_parsed_off_the_event_loop(
    client: TestClient, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.documents import routes

    loops_seen: list[bool] = []

    def recording_parse(body: bytes, boundary: str) -> Any:
        try:
            asyncio.get_running_loop()
            loops_seen.append(True)
        except RuntimeError:
            loops_seen.append(False)  # a worker thread: the event loop keeps serving
        return parse_form(body, boundary)

    monkeypatch.setattr(routes, "parse_form", recording_parse)

    assert publish(client, engine).status_code == 201
    assert loops_seen == [False]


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
    engine: Engine, settings: Settings
) -> None:
    small = make_client(settings=replace(settings, document_max_bytes=16), engine=engine)

    response = publish(small, engine, content=b"[Placeholder]" + b"x" * 100)

    assert response.status_code == 413
    assert response.json() == {"detail": "The file is too large."}
    assert version_count(engine) == 0 and stored_contents(engine) == {}


@pytest.fixture
def failing_content_insert(engine: Engine) -> Iterator[None]:
    """Every INSERT into document_contents fails, after the version row is written."""

    def refuse(
        conn: Any, cursor: Any, statement: str, parameters: Any, context: Any, executemany: bool
    ) -> None:
        if statement.lstrip().upper().startswith("INSERT INTO DOCUMENT_CONTENTS"):
            raise RuntimeError("simulated failure while saving a document")

    event.listen(engine, "before_cursor_execute", refuse)
    yield
    event.remove(engine, "before_cursor_execute", refuse)


def test_a_failed_save_keeps_the_stored_documents_and_saves_nothing(
    client: TestClient, engine: Engine, request: pytest.FixtureRequest
) -> None:
    content = placeholder("account_rules", "en")
    first = published_id(publish(client, engine, version="1", content=content))
    request.getfixturevalue("failing_content_insert")
    failing = TestClient(client.app, base_url=BASE_URL, raise_server_exceptions=False)

    response = publish(failing, engine, version="2", content=b"[Placeholder: version 2]")

    assert response.status_code == 500
    assert version_count(engine) == 1  # no version without its file
    assert stored_contents(engine) == {first: content}
    download = failing.get(f"/documents/{first}/file")
    assert download.status_code == 200 and download.content == content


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
    client: TestClient, engine: Engine
) -> None:
    for round_number in range(3):
        statuses = publish_together(client, engine, version=f"race-{round_number}")

        assert sorted(statuses) == [201, 409]
    assert version_count(engine) == 3
    with Session(engine) as db:
        version_ids = {str(version_id) for version_id in db.scalars(select(DocumentVersion.id))}
    # The refused publication left no content behind; each version has its own.
    assert set(stored_contents(engine)) == version_ids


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
