"""A NUL character in the public text inputs of sign-in and invitation acceptance (#48): never a
500, and nothing said about whether an account exists."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.models import UsageEvent
from tests.factories import create_invitation, create_organisation, create_user

NUL = "\x00"


def events(engine: Engine) -> list[tuple[str, Any]]:
    with Session(engine) as db:
        return [(row.kind, row.user_id) for row in db.scalars(select(UsageEvent))]


@pytest.mark.parametrize("email", [f"a{NUL}@example.test", f"taken@example.test{NUL}", NUL])
def test_a_nul_in_the_sign_in_email_is_a_failed_login_for_an_unknown_account(
    client: TestClient, engine: Engine, email: str
) -> None:
    create_user(engine, email="taken@example.test")

    response = client.post("/auth/login", json={"email": email, "password": "x"})
    unknown = client.post("/auth/login", json={"email": "no@example.test", "password": "x"})

    assert response.status_code == 401, response.text
    assert response.json() == unknown.json()
    assert events(engine) == [("login_failed", None), ("login_failed", None)]


def test_a_nul_in_the_password_is_a_wrong_password(client: TestClient, engine: Engine) -> None:
    user = create_user(engine)

    response = client.post(
        "/auth/login", json={"email": user.email, "password": user.password + NUL}
    )

    assert response.status_code == 401, response.text
    assert events(engine) == [("login_failed", user.id)]


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/invitations/check", {"token": f"a{NUL}b"}),
        ("/invitations/accept", {"token": f"a{NUL}b", "password": "a long enough password"}),
    ],
)
def test_a_nul_in_an_invitation_token_is_an_invalid_link(
    client: TestClient, path: str, body: dict[str, str]
) -> None:
    assert client.post(path, json=body).status_code == 404


def test_a_nul_in_a_new_password_is_accepted_or_refused_never_a_500(
    client: TestClient, engine: Engine
) -> None:
    invitation = create_invitation(engine, create_organisation(engine))
    password = f"a long enough{NUL}password for any setting"

    accepted = client.post(
        "/invitations/accept", json={"token": invitation.token, "password": password}
    )

    assert accepted.status_code == 200, accepted.text
    again = client.post("/auth/login", json={"email": invitation.email, "password": password})
    assert again.status_code == 200
