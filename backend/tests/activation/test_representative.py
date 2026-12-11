"""Who may confirm (owner decision, 11 Dec 2026, option A).

The first activation is for the organisation's representative only: the user named (by email) on
the organisation's earliest invitation that is neither revoked nor expired unused (a used
invitation counts as live). Any other member gets 403 `not_organisation_representative`. A renewal
may be confirmed by any member.
"""

import uuid
from datetime import timedelta

from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import utc_now
from app.models import Acceptance
from tests.activation.support import (
    activate,
    activation,
    hosted_client,
    organisation_member,
    organisation_row,
    publish_organisation_documents,
)
from tests.factories import create_invitation, create_organisation, create_session, create_user

NOT_REPRESENTATIVE = {
    "detail": "Only your organisation's representative can activate it.",
    "reason": "not_organisation_representative",
}


def acceptance_count(engine: Engine) -> int:
    with Session(engine) as db:
        return db.scalar(select(func.count()).select_from(Acceptance)) or 0


def joined(engine: Engine, organisation_id: uuid.UUID, email: str) -> str:
    """A user with this email in the organisation, and a session token."""
    user = create_user(engine, email=email, organisation_id=organisation_id)
    return create_session(engine, user.id)


def test_the_earliest_invited_member_activates_and_a_later_one_gets_403(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    documents = publish_organisation_documents(client, engine)
    representative, representative_token = organisation_member(engine)
    _, later_token = organisation_member(engine, organisation_id=representative.organisation_id)

    assert activation(client, later_token).json()["can_confirm"] is False
    refused = activate(client, later_token, documents)

    assert (refused.status_code, refused.json()) == (403, NOT_REPRESENTATIVE)
    assert acceptance_count(engine) == 0
    assert organisation_row(engine, representative.organisation_id).status == "pending_activation"

    assert activation(client, representative_token).json()["can_confirm"] is True
    response = activate(client, representative_token, documents)
    assert response.status_code == 201, response.text
    assert response.json()["user_id"] == str(representative.id)


def test_a_revoked_or_expired_unused_first_invitation_passes_to_the_next_live_one(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    documents = publish_organisation_documents(client, engine)
    organisation_id = create_organisation(engine, status="pending_activation")
    now = utc_now()
    create_invitation(engine, organisation_id, email="revoked@example.test", revoked_at=now)
    create_invitation(
        engine, organisation_id, email="expired@example.test", expires_at=now - timedelta(hours=1)
    )
    create_invitation(engine, organisation_id, email="named@example.test", used_at=now)
    create_invitation(engine, organisation_id, email="later@example.test", used_at=now)
    named = joined(engine, organisation_id, "named@example.test")
    later = joined(engine, organisation_id, "later@example.test")

    assert activation(client, later).json()["can_confirm"] is False
    assert activation(client, named).json()["can_confirm"] is True
    assert activate(client, later, documents).status_code == 403
    assert activate(client, named, documents).status_code == 201


def test_an_unused_live_first_invitation_names_a_representative_who_has_not_joined_yet(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    documents = publish_organisation_documents(client, engine)
    organisation_id = create_organisation(engine, status="pending_activation")
    create_invitation(engine, organisation_id, email="awaited@example.test")  # live, not used yet
    create_invitation(engine, organisation_id, email="early@example.test", used_at=utc_now())
    early = joined(engine, organisation_id, "early@example.test")

    assert activation(client, early).json()["can_confirm"] is False
    assert activate(client, early, documents).json() == NOT_REPRESENTATIVE


def test_the_email_match_follows_the_stored_normalised_form(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    documents = publish_organisation_documents(client, engine)
    organisation_id = create_organisation(engine, status="pending_activation")
    # The factories, like the application, store emails trimmed and lower-cased.
    create_invitation(
        engine, organisation_id, email="  Rep.Person@Example.TEST ", used_at=utc_now()
    )
    token = joined(engine, organisation_id, "REP.person@example.test")

    assert activation(client, token).json()["can_confirm"] is True
    assert activate(client, token, documents).status_code == 201


def test_without_any_live_invitation_nobody_can_activate(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    documents = publish_organisation_documents(client, engine)
    organisation_id = create_organisation(engine, status="pending_activation")
    token = joined(engine, organisation_id, "no-invitation@example.test")

    assert activation(client, token).json()["can_confirm"] is False
    assert activate(client, token, documents).status_code == 403


def test_a_renewal_may_be_confirmed_by_any_member(engine: Engine, settings: Settings) -> None:
    client = hosted_client(engine, settings)
    documents = publish_organisation_documents(client, engine)
    representative, representative_token = organisation_member(engine)
    other, other_token = organisation_member(engine, organisation_id=representative.organisation_id)
    assert activate(client, representative_token, documents).status_code == 201
    assert activation(client, other_token).json()["can_confirm"] is False  # active: nothing to do

    renewed_documents = publish_organisation_documents(client, engine, material=True)
    assert activation(client, other_token).json()["can_confirm"] is True
    response = activate(client, other_token, renewed_documents)

    assert response.status_code == 201, response.text
    assert response.json()["user_id"] == str(other.id)  # the acceptance records who confirmed
    assert organisation_row(engine, other.organisation_id).status == "active"


def test_the_representative_check_comes_after_already_active(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    documents = publish_organisation_documents(client, engine)
    representative, token = organisation_member(engine)
    _, later = organisation_member(engine, organisation_id=representative.organisation_id)
    activate(client, token, documents)

    assert activate(client, later, documents).status_code == 409


def test_an_administrator_without_the_first_invitation_cannot_confirm(
    engine: Engine, settings: Settings
) -> None:
    client = hosted_client(engine, settings)
    documents = publish_organisation_documents(client, engine)
    organisation_id = create_organisation(engine, status="pending_activation")
    administrator = create_user(engine, role="admin", organisation_id=organisation_id)
    token = create_session(engine, administrator.id)

    assert activation(client, token).json()["can_confirm"] is False
    assert activate(client, token, documents).json() == NOT_REPRESENTATIVE
