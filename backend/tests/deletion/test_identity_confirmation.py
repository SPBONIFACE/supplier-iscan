"""An identity confirmation and an organisation-wide deletion (#43, QA D2): a confirmation is
refused while a request is pending, and one already in progress when the request is made is
deleted by the job before it completes."""

import threading
from typing import Any

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.identity import agent as agent_module
from app.models import IdentitySession, Organisation, SupplierIdentity
from tests.auth_support import send_with_session
from tests.contract.test_auth_contract import assert_matches_contract
from tests.deletion.completeness import rows_mentioning
from tests.factories import create_session, create_user
from tests.identity.support import FakeRegistries, candidate, found, make_harness, proposal
from tests.runs_support import work

CANDIDATE = "lei:529900ACME00000000AA"
SUPPLIER = "Acme Supplies SA"
PATH = "/organisation/data-deletion"
CONFIRM = "/identity-sessions/{id}/confirm"


def _setup(engine: Engine, settings: Settings) -> tuple[Any, str, Any, str, str]:
    harness = make_harness(
        engine, settings, FakeRegistries(found(candidate())), [proposal(CANDIDATE)]
    )
    user = create_user(engine)
    token = create_session(engine, user.id)
    with Session(engine) as db:
        organisation = db.get(Organisation, user.organisation_id)
        assert organisation is not None
        name = organisation.name
    opened = send_with_session(
        harness.client,
        "POST",
        "/identity-sessions",
        token,
        json={"name": "Acme", "profile_language": "en", "ui_language": "en"},
    )
    assert opened.status_code == 201, opened.text
    return harness, token, user.organisation_id, name, opened.json()["id"]


def _confirm(harness: Any, token: str, session_id: str) -> Any:
    return send_with_session(
        harness.client,
        "POST",
        f"/identity-sessions/{session_id}/confirm",
        token,
        json={"candidate_id": CANDIDATE},
    )


def _left(engine: Engine, organisation_id: Any) -> tuple[int, int]:
    with Session(engine) as db:
        sessions = db.scalar(
            select(func.count())
            .select_from(IdentitySession)
            .where(IdentitySession.organisation_id == organisation_id)
        )
        identities = db.scalar(
            select(func.count())
            .select_from(SupplierIdentity)
            .where(SupplierIdentity.organisation_id == organisation_id)
        )
    return int(sessions or 0), int(identities or 0)


def test_a_confirmation_is_refused_while_a_deletion_is_pending(
    engine: Engine, settings: Settings
) -> None:
    harness, token, organisation_id, name, session_id = _setup(engine, settings)
    request = send_with_session(
        harness.client, "POST", PATH, token, json={"organisation_name": name}
    )
    assert request.status_code == 202, request.text

    response = _confirm(harness, token, session_id)

    assert response.status_code == 409, response.text
    assert response.json()["reason"] == "deletion_pending"
    assert response.json()["request_id"] == request.json()["id"]
    assert_matches_contract(response, CONFIRM, "post")
    assert _left(engine, organisation_id) == (1, 0)  # nothing stored


def test_a_confirmation_in_progress_when_the_request_is_made_is_deleted_by_the_job(
    engine: Engine, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness, token, organisation_id, name, session_id = _setup(engine, settings)
    entered, release = threading.Event(), threading.Event()
    original = agent_module.IdentityAgent.parent_of

    def slow_parent(self: Any, *args: Any, **kwargs: Any) -> Any:
        entered.set()  # the chat is locked by the confirmation by now
        release.wait(10)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(agent_module.IdentityAgent, "parent_of", slow_parent)
    out: dict[str, Any] = {}

    # 1. The confirmation starts before any request: it passes the pending check, locks the chat
    #    and waits on the registry for the parent group.
    confirmer = threading.Thread(
        target=lambda: out.update(confirm=_confirm(harness, token, session_id)), daemon=True
    )
    confirmer.start()
    assert entered.wait(10)
    # 2. The request is made, and its job runs to its last step, which meets the locked chat.
    request = send_with_session(
        harness.client, "POST", PATH, token, json={"organisation_name": name}
    )
    assert request.status_code == 202, request.text

    def drain() -> None:
        while work(engine, settings):
            pass

    job = threading.Thread(target=drain, daemon=True)
    job.start()
    job.join(1.0)
    assert job.is_alive(), "the job did not wait for the chat"
    # 3. The confirmation stores its identity and commits; the job then goes on.
    release.set()
    confirmer.join(20)
    job.join(30)
    assert not confirmer.is_alive() and not job.is_alive()

    assert out["confirm"].status_code == 200, out["confirm"].text
    latest = send_with_session(harness.client, "GET", f"{PATH}/latest", token).json()
    assert latest["status"] == "completed"
    assert latest["counts"]["identity_chats"] == 1
    assert _left(engine, organisation_id) == (0, 0)
    assert rows_mentioning(engine, [SUPPLIER]) == []
