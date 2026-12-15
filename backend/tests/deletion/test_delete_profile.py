"""DELETE /runs/{id} (#43, criteria 1, 4 and 5): a profile is deleted, its record stays."""

import uuid
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import utc_now
from app.models import LlmUsage, Organisation, ProfileRun, UsageEvent
from tests.auth_support import send_with_session
from tests.contract.test_auth_contract import assert_matches_contract
from tests.deletion.completeness import assert_profile_deleted, linked_rows, rows_mentioning
from tests.deletion.support import Profile, full_profile
from tests.documents.support import publish
from tests.factories import create_organisation, create_session, create_user
from tests.isolation_support import OwnedResource, OwnerOrganisation, assert_organisation_isolation
from tests.support import make_client
from tests.test_route_access import application, routes_of


def _member(engine: Engine, organisation_id: uuid.UUID) -> str:
    return create_session(engine, create_user(engine, organisation_id=organisation_id).id)


def _delete(client: TestClient, token: str, run_id: uuid.UUID) -> Any:
    return send_with_session(client, "DELETE", f"/runs/{run_id}", token)


def _set_quota(engine: Engine, organisation_id: uuid.UUID, quota: int) -> None:
    with Session(engine) as db:
        db.execute(
            update(Organisation)
            .where(Organisation.id == organisation_id)
            .values(profile_quota=quota)
        )
        db.commit()


def test_a_member_deletes_a_profile_and_its_record_stays(
    client: TestClient, engine: Engine
) -> None:
    organisation_id = create_organisation(engine)
    _set_quota(engine, organisation_id, 5)
    token = _member(engine, organisation_id)
    profile = full_profile(engine, organisation_id)
    other = full_profile(engine, organisation_id, "Other Pumps SA", "other-pumps.example")
    before = send_with_session(client, "GET", "/organisation", token).json()["profiles_remaining"]

    response = _delete(client, token, profile.run_id)

    assert response.status_code == 204, response.text
    assert response.content == b""
    assert_matches_contract(response, "/runs/{id}", "delete")
    assert_profile_deleted(engine, [profile.run_id], [profile.identity_id], profile.needles)
    # The quota does not change: a deleted profile still counts (owner decision, 27 Oct 2026).
    after = send_with_session(client, "GET", "/organisation", token).json()["profiles_remaining"]
    assert after == before == 3
    # The cost records keep the run id.
    with Session(engine) as db:
        usage_runs = set(db.scalars(select(LlmUsage.run_id)))
        events = list(db.scalars(select(UsageEvent).where(UsageEvent.kind == "profile_deleted")))
    assert profile.run_id in usage_runs
    assert [(event.organisation_id, event.cost) for event in events] == [(organisation_id, None)]
    assert events[0].user_id is not None
    # GET /runs omits it; the other profile is untouched.
    listed = send_with_session(client, "GET", "/runs", token).json()["items"]
    assert [item["id"] for item in listed] == [str(other.run_id)]
    assert linked_rows(engine, [other.run_id], [other.identity_id]) != {}
    assert rows_mentioning(engine, other.needles) != []


# A valid request for every route that names a run, a fact or a statement: a body that passes
# validation, so that the answer is the run lookup's.
BODIES: dict[tuple[str, str], dict[str, Any] | None] = {
    ("GET", "/runs/{id}"): None,
    ("DELETE", "/runs/{id}"): None,
    ("GET", "/runs/{id}/sources"): None,
    ("GET", "/runs/{id}/failures"): None,
    ("GET", "/runs/{id}/facts"): None,
    ("GET", "/runs/{id}/assessment"): None,
    ("PUT", "/runs/{id}/criteria"): {"criteria": ["ISO 9001"], "version": 0},
    ("POST", "/runs/{id}/fit"): None,
    ("PUT", "/runs/{id}/buyer-context"): {"relationship": "new", "version": 0},
    ("POST", "/runs/{id}/recommendations"): None,
    ("GET", "/runs/{id}/buyer-inputs"): None,
    ("PUT", "/runs/{id}/buyer-inputs/{field}"): {"text": "A note", "version": 0},
    ("GET", "/runs/{id}/pdf"): None,
    ("POST", "/runs/{id}/stop"): None,
    ("POST", "/runs/{id}/resume"): None,
    ("PATCH", "/facts/{id}"): {"status": "approved", "version": 1},
    ("PATCH", "/assessment-statements/{id}"): {"status": "approved", "version": 1},
    ("GET", "/comparison"): None,
}


def _route_table() -> set[tuple[str, str]]:
    named = ("/facts/{id}", "/assessment-statements/{id}", "/comparison")
    paths = [
        (route.path or "", route.methods or set())
        for route in routes_of(application().routes)
        if isinstance(route.original_route, APIRoute)
    ]
    return {
        (method, path)
        for path, methods in paths
        if path.startswith("/runs/{id}") or path in named
        for method in methods
        if method != "HEAD"
    }


def test_the_route_table_is_complete() -> None:
    # A new route on a run fails here until it is in the table below (and so tested).
    assert _route_table() == set(BODIES)


def _path(template: str, profile: Profile, other_run: uuid.UUID) -> str:
    if template == "/comparison":
        return f"/comparison?run_ids={profile.run_id}&run_ids={other_run}"
    if template == "/facts/{id}":
        return f"/facts/{profile.fact_id}"
    if template == "/assessment-statements/{id}":
        return f"/assessment-statements/{profile.statement_id}"
    return template.replace("{id}", str(profile.run_id)).replace("{field}", "notes")


@pytest.mark.parametrize(("method", "template"), sorted(BODIES))
def test_every_route_of_a_deleted_profile_answers_404(
    client: TestClient, engine: Engine, method: str, template: str
) -> None:
    organisation_id = create_organisation(engine)
    token = _member(engine, organisation_id)
    profile = full_profile(engine, organisation_id)
    other = full_profile(engine, organisation_id, "Other Pumps SA", "other-pumps.example")
    assert _delete(client, token, profile.run_id).status_code == 204
    body = BODIES[(method, template)]

    response = send_with_session(
        client,
        method,
        _path(template, profile, other.run_id),
        token,
        **({"json": body} if body is not None else {}),
    )

    assert response.status_code == 404, response.text
    assert response.json() == {"detail": "Not found."}
    assert profile.legal_name not in response.text
    # Nothing was written for the deleted run.
    assert linked_rows(engine, [profile.run_id], [profile.identity_id]) == {}


def test_deletion_is_isolated_between_organisations(client: TestClient, engine: Engine) -> None:
    def make_run(engine: Engine, owner: OwnerOrganisation) -> OwnedResource:
        profile = full_profile(engine, owner.id)
        return OwnedResource(
            path=f"/runs/{profile.run_id}",
            missing_path=f"/runs/{uuid.uuid4()}",
            marker=profile.legal_name,
        )

    # 401 without a valid session, 404 for another organisation's member and for an
    # administrator of another organisation, 204 for the owning member (last).
    assert_organisation_isolation(client, engine, "DELETE", make_run)


def test_a_second_deletion_answers_404(client: TestClient, engine: Engine) -> None:
    organisation_id = create_organisation(engine)
    token = _member(engine, organisation_id)
    profile = full_profile(engine, organisation_id)

    first = _delete(client, token, profile.run_id)
    second = _delete(client, token, profile.run_id)

    assert (first.status_code, second.status_code) == (204, 404)
    assert_matches_contract(second, "/runs/{id}", "delete")
    with Session(engine) as db:
        kinds = list(
            db.scalars(select(UsageEvent.kind).where(UsageEvent.kind == "profile_deleted"))
        )
    assert kinds == ["profile_deleted"]


def test_a_hosted_administrator_gets_members_only(engine: Engine, settings: Settings) -> None:
    hosted = make_client(settings=replace(settings, instance_mode="hosted"), engine=engine)
    organisation_id = create_organisation(engine)
    admin = create_session(
        engine, create_user(engine, role="admin", organisation_id=organisation_id).id
    )
    profile = full_profile(engine, organisation_id)

    response = _delete(hosted, admin, profile.run_id)
    missing = _delete(hosted, admin, uuid.uuid4())

    assert response.status_code == missing.status_code == 403
    assert response.json() == missing.json()
    assert response.json()["reason"] == "members_only"
    assert_matches_contract(response, "/runs/{id}", "delete")
    assert linked_rows(engine, [profile.run_id], [profile.identity_id]) != {}


def test_deletion_succeeds_while_the_account_rules_are_pending(
    client: TestClient, engine: Engine
) -> None:
    publish(client, engine)  # a published account_rules version the member has not accepted
    organisation_id = create_organisation(engine)
    token = _member(engine, organisation_id)
    profile = full_profile(engine, organisation_id)
    refused = send_with_session(client, "GET", "/runs", token)
    assert refused.json()["reason"] == "account_rules_not_accepted"

    response = _delete(client, token, profile.run_id)

    assert response.status_code == 204, response.text
    assert_profile_deleted(engine, [profile.run_id], [profile.identity_id], profile.needles)


def test_deletion_succeeds_while_the_organisation_must_renew(
    engine: Engine, settings: Settings
) -> None:
    hosted = make_client(settings=replace(settings, instance_mode="hosted"), engine=engine)
    organisation_id = create_organisation(engine, status="acceptance_renewal_required")
    token = _member(engine, organisation_id)
    profile = full_profile(engine, organisation_id)
    refused = send_with_session(hosted, "GET", "/runs", token)
    assert refused.json()["reason"] == "organisation_acceptance_renewal_required"

    response = _delete(hosted, token, profile.run_id)

    assert response.status_code == 204, response.text
    assert_profile_deleted(engine, [profile.run_id], [profile.identity_id], profile.needles)


def test_deletion_succeeds_after_access_has_ended(client: TestClient, engine: Engine) -> None:
    organisation_id = create_organisation(engine, access_ends_at=utc_now() - timedelta(days=1))
    token = _member(engine, organisation_id)
    profile = full_profile(engine, organisation_id)

    response = _delete(client, token, profile.run_id)

    assert response.status_code == 204, response.text
    assert_profile_deleted(engine, [profile.run_id], [profile.identity_id], profile.needles)


def test_a_shared_identity_goes_with_the_last_profile_that_uses_it(
    client: TestClient, engine: Engine
) -> None:
    organisation_id = create_organisation(engine)
    token = _member(engine, organisation_id)
    first = full_profile(engine, organisation_id)
    second = full_profile(engine, organisation_id, identity_id=first.identity_id)

    assert _delete(client, token, first.run_id).status_code == 204
    # The record, and both chats that led to it, stay while the second profile uses it.
    assert linked_rows(engine, [], [first.identity_id]) == {
        "identity_sessions": 2,
        "supplier_identities": 1,
    }
    assert _delete(client, token, second.run_id).status_code == 204

    assert_profile_deleted(
        engine, [first.run_id, second.run_id], [first.identity_id], first.needles
    )


def test_a_deleted_record_keeps_no_supplier_content(client: TestClient, engine: Engine) -> None:
    organisation_id = create_organisation(engine)
    token = _member(engine, organisation_id)
    profile = full_profile(engine, organisation_id)

    _delete(client, token, profile.run_id)

    with Session(engine) as db:
        run = db.get(ProfileRun, profile.run_id)
        assert run is not None
        assert run.identity_id is None and run.deleted_at is not None
        assert run.counts_against_quota is True
        assert run.status == "completed"  # a finished run keeps its outcome
