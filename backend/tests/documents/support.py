"""Helpers for the published documents and acceptances tests (#41).

Every document a test publishes is a clearly marked placeholder read from `placeholders/` (or
random bytes, for the byte-exactness checks): no test contains drafted document text.
"""

import secrets
from pathlib import Path
from typing import Any

import httpx2
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from tests.auth_support import send_with_session
from tests.factories import TestUser, create_session, create_user

PLACEHOLDERS = Path(__file__).resolve().parent / "placeholders"
PUBLISH = "/admin/document-versions"


def placeholder(kind: str = "account_rules", language: str = "en") -> bytes:
    return (PLACEHOLDERS / f"{kind}.{language}.txt").read_bytes()


def admin_token(engine: Engine) -> str:
    return create_session(engine, create_user(engine, role="admin").id)


def publish(
    client: TestClient,
    engine: Engine,
    kind: str = "account_rules",
    language: str = "en",
    version: str | None = None,
    material: bool | str = False,
    content: bytes | None = None,
    file_name: str = "document.txt",
    media_type: str = "text/plain",
    token: str | None = None,
) -> httpx2.Response:
    """Publish a version as a (new) administrator; a placeholder file unless `content` is given."""
    data = {
        "kind": kind,
        "language": language,
        "version": version or secrets.token_hex(3),
        "material": material if isinstance(material, str) else str(material).lower(),
    }
    body = content if content is not None else placeholder_or_default(kind, language)
    return send_with_session(
        client,
        "POST",
        PUBLISH,
        token or admin_token(engine),
        data=data,
        files={"file": (file_name, body, media_type)},
    )


def placeholder_or_default(kind: str, language: str) -> bytes:
    path = PLACEHOLDERS / f"{kind}.{language}.txt"
    if path.exists():
        return path.read_bytes()
    return f"[Placeholder: {kind} ({language}), to be supplied by the owner]\n".encode()


def published_id(response: httpx2.Response) -> str:
    assert response.status_code == 201, response.text
    value: str = response.json()["id"]
    return value


def member_with_token(engine: Engine, **kwargs: Any) -> tuple[TestUser, str]:
    member = create_user(engine, **kwargs)
    return member, create_session(engine, member.id)


def accept(
    client: TestClient, token: str, document_version_id: str, language: str = "en"
) -> httpx2.Response:
    return send_with_session(
        client,
        "POST",
        "/me/acceptances",
        token,
        json={"document_version_id": document_version_id, "language": language},
    )
