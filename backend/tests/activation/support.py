"""Helpers for the organisation activation tests (#41, part 2).

Every document a test publishes is a clearly marked placeholder (`tests.documents.support`), and
the authority statement is the shipped placeholder content file: no test contains drafted text.
Numbers (access periods) are arbitrary test values, not product terms.
"""

import secrets
import uuid
from dataclasses import replace
from datetime import datetime
from typing import Any

import httpx2
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import utc_now
from app.models import Organisation
from tests.auth_support import send_with_session
from tests.documents.support import publish, published_id
from tests.factories import (
    TestUser,
    create_invitation,
    create_organisation,
    create_session,
    create_user,
)
from tests.support import make_client

ACTIVATION = "/organisation/activation"
LEGAL_ENTITY = {"legal_name": "Example Buyer SA", "country": "FR", "registration_id": "123"}
# The shipped placeholder statement (backend/app/content/authority-statement.example.json).
STATEMENTS = {
    "en": "[Placeholder: authority statement (en), to be supplied by the owner]",
    "fr": "[Placeholder: authority statement (fr), to be supplied by the owner]",
}


def hosted_client(engine: Engine, settings: Settings) -> TestClient:
    return make_client(settings=replace(settings, instance_mode="hosted"), engine=engine)


def publish_organisation_documents(
    client: TestClient, engine: Engine, language: str = "en", material: bool = False
) -> list[str]:
    """A new `terms` and `data_processing` version in `language`: their ids, in that order."""
    return [
        published_id(publish(client, engine, kind=kind, language=language, material=material))
        for kind in ("terms", "data_processing")
    ]


def organisation_member(
    engine: Engine,
    status: str = "pending_activation",
    access_period_days: int | None = None,
    access_ends_at: datetime | None = None,
    organisation_id: Any = None,
) -> tuple[TestUser, str]:
    """A member (and a session) of a new organisation in `status`, or of `organisation_id`.

    The member joins through an invitation, used, as in the real flow: the first member of a new
    organisation is therefore its representative (earliest live invitation); a member added to an
    existing organisation is invited later and is not."""
    if organisation_id is None:
        organisation_id = create_organisation(engine, status=status, access_ends_at=access_ends_at)
        with Session(engine) as db:
            db.get_one(Organisation, organisation_id).access_period_days = access_period_days
            db.commit()
    organisation_id = uuid.UUID(str(organisation_id))
    email = f"member-{secrets.token_hex(4)}@example.test"
    create_invitation(engine, organisation_id, email=email, used_at=utc_now())
    member = create_user(engine, email=email, organisation_id=organisation_id)
    return member, create_session(engine, member.id)


def activate(
    client: TestClient,
    token: str,
    document_version_ids: list[str],
    language: str = "en",
    legal_entity: dict[str, Any] | None = None,
    authority_confirmed: Any = True,
) -> httpx2.Response:
    return send_with_session(
        client,
        "POST",
        ACTIVATION,
        token,
        json={
            "legal_entity": legal_entity if legal_entity is not None else LEGAL_ENTITY,
            "language": language,
            "document_version_ids": document_version_ids,
            "authority_confirmed": authority_confirmed,
        },
    )


def activation(client: TestClient, token: str, language: str = "en") -> httpx2.Response:
    return send_with_session(client, "GET", f"{ACTIVATION}?lang={language}", token)


def organisation_row(engine: Engine, organisation_id: Any) -> Organisation:
    with Session(engine, expire_on_commit=False) as db:
        return db.get_one(Organisation, organisation_id)


def me(client: TestClient, token: str) -> dict[str, Any]:
    response = send_with_session(client, "GET", "/auth/me", token)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body
