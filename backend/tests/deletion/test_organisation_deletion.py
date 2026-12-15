"""Deletion of all the organisation's data (#43, criteria 3 to 5): preview, request, job, status,
latest record, refusal of new work while pending, retry after a failure."""

import uuid
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import utc_now
from app.deletion import job as deletion_job
from app.deletion.job import DELETION_JOB
from app.deletion.service import Actor, delete_organisation_data
from app.models import (
    DataDeletionRequest,
    Job,
    LlmUsage,
    Organisation,
    ProfileRun,
    UsageEvent,
    User,
)
from app.runs import wake
from tests.auth_support import send_with_session
from tests.contract.test_auth_contract import assert_matches_contract
from tests.deletion.completeness import (
    assert_organisation_deleted,
    organisation_rows,
    rows_mentioning,
)
from tests.deletion.support import add_identity_chat, full_profile
from tests.documents.support import publish
from tests.factories import create_organisation, create_session, create_user
from tests.isolation_support import OwnedResource, OwnerOrganisation, assert_organisation_isolation
from tests.runs_support import create_identity, work
from tests.support import make_client

ORGANISATION = "Acme Buyers"
PATH = "/organisation/data-deletion"
UNCONFIRMED = "Quillon Fasteners Ltd"


def _member(engine: Engine, organisation_id: uuid.UUID) -> tuple[uuid.UUID, str]:
    user = create_user(engine, organisation_id=organisation_id)
    return user.id, create_session(engine, user.id)


def _request(client: TestClient, token: str, name: str = ORGANISATION) -> Any:
    return send_with_session(client, "POST", PATH, token, json={"organisation_name": name})


def _organisation_with_data(engine: Engine) -> tuple[uuid.UUID, list[Any]]:
    organisation_id = create_organisation(engine, name=ORGANISATION)
    profiles = [
        full_profile(engine, organisation_id),
        full_profile(engine, organisation_id, "Other Pumps SA", "other-pumps.example"),
        full_profile(
            engine, organisation_id, "Running Gears AG", "running-gears.example", status="running"
        ),
    ]
    add_identity_chat(engine, organisation_id, UNCONFIRMED)  # never confirmed
    return organisation_id, profiles


def _drain(engine: Engine, settings: Settings) -> None:
    while work(engine, settings):
        pass


def test_the_preview_counts_without_deleting(client: TestClient, engine: Engine) -> None:
    organisation_id, profiles = _organisation_with_data(engine)
    _, token = _member(engine, organisation_id)

    response = send_with_session(client, "GET", f"{PATH}/preview", token)

    assert response.status_code == 200, response.text
    assert_matches_contract(response, f"{PATH}/preview", "get")
    assert response.json() == {
        "profiles": 3,
        "source_documents": 3,
        "facts": 3,
        "assessment_statements": 3,
        "buyer_inputs": 9,
        "identity_chats": 4,
    }
    assert rows_mentioning(engine, profiles[0].needles) != []


def test_a_request_deletes_every_profile_and_every_identity_chat(
    client: TestClient, engine: Engine, settings: Settings
) -> None:
    organisation_id, profiles = _organisation_with_data(engine)
    user_id, token = _member(engine, organisation_id)
    other_organisation = create_organisation(engine, name="Other Buyers")
    kept = full_profile(engine, other_organisation, "Kept Castings BV", "kept-castings.example")

    response = _request(client, token)

    assert response.status_code == 202, response.text
    assert_matches_contract(response, PATH, "post")
    body = response.json()
    assert (body["status"], body["counts"], body["completed_at"]) == ("pending", None, None)
    assert body["requested_by"] == str(user_id)
    request_id = body["id"]
    with Session(engine) as db:
        payloads = [job.payload for job in db.scalars(select(Job).where(Job.kind == DELETION_JOB))]
    assert [payload["request_id"] for payload in payloads] == [request_id]

    _drain(engine, settings)

    status = send_with_session(client, "GET", f"{PATH}/{request_id}", token)
    assert status.status_code == 200, status.text
    assert_matches_contract(status, f"{PATH}/{{id}}", "get")
    done = status.json()
    assert done["status"] == "completed"
    assert done["completed_at"] is not None
    assert done["counts"] == {
        "profiles": 3,
        "source_documents": 3,
        "facts": 3,
        "assessment_statements": 3,
        "buyer_inputs": 9,
        "identity_chats": 4,
    }
    needles = [needle for profile in profiles for needle in profile.needles] + [UNCONFIRMED]
    assert_organisation_deleted(engine, organisation_id, needles)
    # The running run was stopped; every run stays as a deleted record that counts.
    with Session(engine) as db:
        runs = list(
            db.scalars(select(ProfileRun).where(ProfileRun.organisation_id == organisation_id))
        )
        assert {run.status for run in runs} == {"completed", "stopped"}
        assert all(run.counts_against_quota for run in runs)
        # Kept: the organisation, its users, usage and LLM usage records, the request.
        assert db.get(Organisation, organisation_id) is not None
        assert db.scalar(select(func.count()).select_from(User)) == 1
        assert db.scalar(select(func.count()).select_from(LlmUsage)) == 8
        kinds = list(db.scalars(select(UsageEvent.kind).where(UsageEvent.user_id == user_id)))
        assert kinds == ["organisation_data_deleted"]
    # Another organisation's data is untouched.
    assert organisation_rows(engine, other_organisation) != {}
    assert rows_mentioning(engine, kept.needles) != []


def test_a_mismatched_name_is_refused_and_nothing_is_queued(
    client: TestClient, engine: Engine
) -> None:
    organisation_id, _ = _organisation_with_data(engine)
    _, token = _member(engine, organisation_id)

    for typed in ("acme buyers", f" {ORGANISATION}", "Other Buyers"):
        response = _request(client, token, typed)
        assert response.status_code == 422, response.text
        assert_matches_contract(response, PATH, "post")
        assert response.json()["errors"][0]["field"] == "organisation_name"
        assert typed not in response.text
    empty = send_with_session(client, "POST", PATH, token, json={"organisation_name": ""})
    assert empty.status_code == 422
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(DataDeletionRequest)) == 0
        assert db.scalar(select(func.count()).select_from(Job).where(Job.kind == DELETION_JOB)) == 0


def test_while_pending_new_work_and_a_second_request_are_refused(
    client: TestClient, engine: Engine
) -> None:
    organisation_id, _ = _organisation_with_data(engine)
    _, token = _member(engine, organisation_id)
    identity_id = create_identity(engine, organisation_id, legal_name="Fresh Supplier SA")
    request_id = _request(client, token).json()["id"]

    second = _request(client, token)
    run = send_with_session(client, "POST", "/runs", token, json={"identity_id": str(identity_id)})
    chat = send_with_session(
        client,
        "POST",
        "/identity-sessions",
        token,
        json={"name": "Another Supplier", "profile_language": "en", "ui_language": "en"},
    )

    for response, template in ((second, PATH), (run, "/runs"), (chat, "/identity-sessions")):
        assert response.status_code == 409, response.text
        assert response.json() == {
            "detail": (
                "A deletion of your organisation's data is in progress. "
                "Try again once it has finished."
            ),
            "reason": "deletion_pending",
            "request_id": request_id,
        }
        assert_matches_contract(response, template, "post")
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(DataDeletionRequest)) == 1
        started = db.scalar(
            select(func.count())
            .select_from(ProfileRun)
            .where(ProfileRun.identity_id == identity_id)
        )
        assert started == 0
    # Another organisation is not affected.
    other_organisation = create_organisation(engine, name="Other Buyers")
    _, other = _member(engine, other_organisation)
    other_identity = create_identity(engine, other_organisation)
    allowed = send_with_session(
        client, "POST", "/runs", other, json={"identity_id": str(other_identity)}
    )
    assert allowed.status_code == 202, allowed.text


def test_new_work_is_allowed_again_once_the_request_completes(
    client: TestClient, engine: Engine, settings: Settings
) -> None:
    organisation_id, _ = _organisation_with_data(engine)
    _, token = _member(engine, organisation_id)
    _request(client, token)
    _drain(engine, settings)
    identity_id = create_identity(engine, organisation_id, legal_name="Fresh Supplier SA")

    run = send_with_session(client, "POST", "/runs", token, json={"identity_id": str(identity_id)})

    assert run.status_code == 202, run.text


def test_a_failed_request_is_followed_by_one_that_completes_the_work(
    client: TestClient, engine: Engine, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    organisation_id, profiles = _organisation_with_data(engine)
    _, token = _member(engine, organisation_id)
    original = delete_organisation_data  # what the job calls
    steps = {"done": 0}

    def fails_after_one_profile(*args: Any, **kwargs: Any) -> Any:
        hook = kwargs["on_step"]

        def step(db: Session, counts: Any) -> None:
            if steps["done"] >= 1:  # the first profile is deleted and committed, then it fails
                raise RuntimeError("the database went away")
            steps["done"] += 1
            hook(db, counts)

        return original(*args, **{**kwargs, "on_step": step})

    monkeypatch.setattr(deletion_job, "delete_organisation_data", fails_after_one_profile)
    failed_id = _request(client, token).json()["id"]
    _drain(engine, settings)  # three attempts, then `failed`

    failed = send_with_session(client, "GET", f"{PATH}/{failed_id}", token).json()
    assert (failed["status"], failed["counts"], failed["completed_at"]) == ("failed", None, None)
    with Session(engine) as db:
        states = list(db.scalars(select(Job.state).where(Job.kind == DELETION_JOB)))
        deleted = db.scalar(
            select(func.count()).select_from(ProfileRun).where(ProfileRun.deleted_at.is_not(None))
        )
    assert states == ["failed"]
    assert deleted == 1
    assert organisation_rows(engine, organisation_id) != {}

    monkeypatch.undo()
    retry = _request(client, token)
    assert retry.status_code == 202, retry.text
    _drain(engine, settings)

    done = send_with_session(client, "GET", f"{PATH}/{retry.json()['id']}", token).json()
    assert done["status"] == "completed"
    assert done["counts"]["profiles"] == 2  # what the failed request left
    needles = [needle for profile in profiles for needle in profile.needles] + [UNCONFIRMED]
    assert_organisation_deleted(engine, organisation_id, needles)


def test_the_function_is_idempotent(engine: Engine) -> None:
    organisation_id, profiles = _organisation_with_data(engine)
    with Session(engine) as db:
        first = delete_organisation_data(db, organisation_id, Actor(organisation_id), "retention")
        second = delete_organisation_data(db, organisation_id, Actor(organisation_id), "retention")

    assert first["profiles"] == 3 and first["identity_sessions"] == 4
    assert set(second.as_dict().values()) == {0}
    needles = [needle for profile in profiles for needle in profile.needles] + [UNCONFIRMED]
    assert_organisation_deleted(engine, organisation_id, needles)


def test_the_request_starts_the_worker_as_a_run_start_does(
    engine: Engine, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[str] = []
    monkeypatch.setattr(wake, "start_worker_job", started.append)
    client = make_client(settings=replace(settings, worker_job_name="iscan-worker"), engine=engine)
    organisation_id, _ = _organisation_with_data(engine)
    _, token = _member(engine, organisation_id)

    assert _request(client, token).status_code == 202
    assert _request(client, token).status_code == 409

    assert started == ["iscan-worker"]


def test_the_latest_request_is_readable_by_every_member_and_never_another_organisations(
    client: TestClient, engine: Engine, settings: Settings
) -> None:
    organisation_id, _ = _organisation_with_data(engine)
    requester_id, requester = _member(engine, organisation_id)
    _, colleague = _member(engine, organisation_id)
    other_organisation = create_organisation(engine, name="Other Buyers")
    _, outsider = _member(engine, other_organisation)

    none_yet = send_with_session(client, "GET", f"{PATH}/latest", colleague)
    assert none_yet.status_code == 404
    assert_matches_contract(none_yet, f"{PATH}/latest", "get")
    request_id = _request(client, requester).json()["id"]
    _drain(engine, settings)

    latest = send_with_session(client, "GET", f"{PATH}/latest", colleague)
    assert latest.status_code == 200, latest.text
    assert_matches_contract(latest, f"{PATH}/latest", "get")
    with Session(engine) as db:
        email = db.scalar(select(User.email).where(User.id == requester_id))
    assert latest.json()["id"] == request_id
    assert latest.json()["requested_by_email"] == email
    assert latest.json()["status"] == "completed"
    assert sum(latest.json()["counts"].values()) > 0
    assert send_with_session(client, "GET", f"{PATH}/latest", outsider).status_code == 404
    outside = send_with_session(client, "GET", f"{PATH}/{request_id}", outsider)
    assert outside.status_code == 404
    assert outside.json() == {"detail": "Not found."}


def test_the_status_endpoint_is_isolated(client: TestClient, engine: Engine) -> None:
    def make_request(engine: Engine, owner: OwnerOrganisation) -> OwnedResource:
        with Session(engine) as db:
            row = DataDeletionRequest(
                organisation_id=owner.id, status="completed", counts={"profiles": 7}
            )
            db.add(row)
            db.commit()
            request_id = row.id
        return OwnedResource(
            path=f"{PATH}/{request_id}",
            missing_path=f"{PATH}/{uuid.uuid4()}",
            marker=str(request_id),
        )

    assert_organisation_isolation(client, engine, "GET", make_request)


@pytest.mark.parametrize(
    ("method", "path", "template"),
    [
        ("GET", f"{PATH}/preview", f"{PATH}/preview"),
        ("POST", PATH, PATH),
        ("GET", f"{PATH}/latest", f"{PATH}/latest"),
        ("GET", f"{PATH}/{uuid.uuid4()}", f"{PATH}/{{id}}"),
    ],
)
def test_a_hosted_administrator_gets_members_only(
    engine: Engine, settings: Settings, method: str, path: str, template: str
) -> None:
    hosted = make_client(settings=replace(settings, instance_mode="hosted"), engine=engine)
    organisation_id, _ = _organisation_with_data(engine)
    admin = create_session(
        engine, create_user(engine, role="admin", organisation_id=organisation_id).id
    )

    response = send_with_session(
        hosted, method, path, admin, json={"organisation_name": ORGANISATION}
    )

    assert response.status_code == 403, response.text
    assert response.json()["reason"] == "members_only"
    assert_matches_contract(response, template, method.lower())


def _all_endpoints(client: TestClient, engine: Engine, token: str, settings: Settings) -> None:
    preview = send_with_session(client, "GET", f"{PATH}/preview", token)
    assert preview.status_code == 200, preview.text
    created = _request(client, token)
    assert created.status_code == 202, created.text
    _drain(engine, settings)
    status = send_with_session(client, "GET", f"{PATH}/{created.json()['id']}", token)
    assert status.status_code == 200 and status.json()["status"] == "completed"
    latest = send_with_session(client, "GET", f"{PATH}/latest", token)
    assert latest.status_code == 200


def test_every_endpoint_works_while_the_account_rules_are_pending(
    client: TestClient, engine: Engine, settings: Settings
) -> None:
    publish(client, engine)
    organisation_id, _ = _organisation_with_data(engine)
    _, token = _member(engine, organisation_id)
    assert send_with_session(client, "GET", "/runs", token).status_code == 403

    _all_endpoints(client, engine, token, settings)


def test_every_endpoint_works_while_the_organisation_must_renew(
    engine: Engine, settings: Settings
) -> None:
    hosted = make_client(settings=replace(settings, instance_mode="hosted"), engine=engine)
    organisation_id = create_organisation(
        engine, name=ORGANISATION, status="acceptance_renewal_required"
    )
    full_profile(engine, organisation_id)
    _, token = _member(engine, organisation_id)
    assert send_with_session(hosted, "GET", "/runs", token).status_code == 403

    _all_endpoints(hosted, engine, token, settings)


def test_every_endpoint_works_after_access_has_ended(
    client: TestClient, engine: Engine, settings: Settings
) -> None:
    organisation_id = create_organisation(
        engine, name=ORGANISATION, access_ends_at=utc_now() - timedelta(days=1)
    )
    full_profile(engine, organisation_id)
    _, token = _member(engine, organisation_id)

    _all_endpoints(client, engine, token, settings)
