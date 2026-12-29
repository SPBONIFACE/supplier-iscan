"""The usage log and the errors list (#48, part 2)."""

import base64
import json
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event, select, update
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import utc_now
from app.deletion.service import Actor, delete_profile
from app.models import Invitation, ProfileRun, UsageEvent, User
from app.organisations import logs
from app.providers.errors import ProviderCallError, ProviderConfigurationRefused
from app.runs.stages import StageContext
from tests.admin_support import assert_requires_administrator, sign_in
from tests.auth_support import send_with_session
from tests.contract.test_auth_contract import assert_matches_contract
from tests.factories import create_invitation, create_organisation, create_session, create_user
from tests.runs_support import add_usage, create_identity, create_run, work
from tests.support import make_client
from tests.test_admin_console import SENTINEL, fill_with_sentinel

SEARCH = "/admin/usage-events/search"
ERRORS = "/admin/errors"
STAGES = ("identity", "collection", "extraction", "assessment")
NOON = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


# Base64 of JSON that is not a list of two strings: the object unpacks to its two keys.
NOT_CURSORS = [
    base64.urlsafe_b64encode(json.dumps(value).encode()).decode()
    for value in (
        {"2026-11-12T00:00:00+00:00": 1, "66666666-6666-4666-8666-666666666666": 2},
        "ab",
        ["2026-11-12T00:00:00+00:00"],
        ["2026-11-12T00:00:00+00:00", 5],
    )
]


@pytest.fixture
def admin(client: TestClient, engine: Engine) -> TestClient:
    sign_in(client, engine, role="admin")
    return client


def search(client: TestClient, **filters: Any) -> dict[str, Any]:
    response = client.post(SEARCH, json=filters)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert_matches_contract(response, SEARCH, "post")
    body: dict[str, Any] = response.json()
    return body


def errors(client: TestClient, **filters: Any) -> dict[str, Any]:
    response = client.get(ERRORS, params=filters)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert_matches_contract(response, ERRORS, "get")
    body: dict[str, Any] = response.json()
    return body


def add_event(
    engine: Engine, kind: str, at: datetime, user: Any = None, organisation: Any = None
) -> uuid.UUID:
    with Session(engine) as db:
        row = UsageEvent(
            kind=kind,
            created_at=at,
            user_id=user.id if user else None,
            organisation_id=user.organisation_id if user else organisation,
        )
        db.add(row)
        db.commit()
        return row.id


def add_run(
    engine: Engine,
    organisation_id: uuid.UUID,
    status: str = "completed",
    **values: Any,
) -> uuid.UUID:
    run_id = create_run(engine, organisation_id, status=status, enqueue=False)
    if values:
        with Session(engine) as db:
            db.execute(update(ProfileRun).where(ProfileRun.id == run_id).values(**values))
            db.commit()
    return run_id


# --- usage log ------------------------------------------------------------------------------


def test_the_log_holds_runs_logins_and_failed_logins_newest_first(
    admin: TestClient, engine: Engine
) -> None:
    organisation_id = create_organisation(engine, name="Northwind")
    user = create_user(engine, email="buyer@example.test", organisation_id=organisation_id)
    add_event(engine, "login", NOON, user)
    add_event(engine, "login_failed", NOON + timedelta(minutes=1), user)
    add_event(engine, "login_failed", NOON + timedelta(minutes=2))
    run = add_run(engine, organisation_id, created_at=NOON + timedelta(minutes=3))
    add_usage(engine, organisation_id, run, cost="0.46")
    uncounted = add_run(
        engine,
        organisation_id,
        "insufficient_sources",
        created_at=NOON + timedelta(minutes=4),
        counts_against_quota=False,
        created_by=user.id,
    )
    for kind in ("run", "profile_deleted", "organisation_data_deleted"):
        add_event(engine, kind, NOON, user)

    body = search(admin, to="2026-11-20")

    assert body["total"] == 5 and body["next_cursor"] is None
    rows = body["events"]
    assert [row["kind"] for row in rows] == ["run", "run", "login_failed", "login_failed", "login"]
    assert rows[0] == {
        "id": str(uncounted),
        "time": "2026-11-20T12:04:00Z",
        "kind": "run",
        "organisation_id": str(organisation_id),
        "organisation_name": "Northwind",
        "user_email": "buyer@example.test",
        "run_id": str(uncounted),
        "run_status": "insufficient_sources",
        "run_counted": False,
        "run_cost_eur": "0",
        "failure": None,
        "role": None,
        "previous_config_id": None,
        "new_config_id": None,
    }
    assert (rows[1]["run_id"], rows[1]["user_email"]) == (str(run), None)
    assert float(rows[1]["run_cost_eur"]) == 0.92  # two calls
    assert (rows[2]["failure"], rows[2]["user_email"], rows[2]["organisation_name"]) == (
        "unknown_account",
        None,
        None,
    )
    assert (rows[3]["failure"], rows[3]["user_email"]) == ("wrong_password", "buyer@example.test")


def test_the_filters(admin: TestClient, engine: Engine) -> None:
    first = create_user(engine, email="ab_c%d@example.test")
    second = create_user(engine, email="abxcyd@example.test")
    days = [datetime(2026, 11, day, tzinfo=UTC) for day in (10, 11, 12)]
    before = add_event(engine, "login", days[1] - timedelta(microseconds=1), first)
    at_start = add_event(engine, "login", days[1], first)
    at_end = add_event(engine, "login_failed", days[2] - timedelta(microseconds=1), second)
    after = add_event(engine, "login", days[2], second)

    def ids(**filters: Any) -> set[str]:
        return {row["id"] for row in search(admin, **filters)["events"]}

    def of(*found: uuid.UUID) -> set[str]:
        return {str(one) for one in found}

    assert ids(**{"from": "2026-11-11", "to": "2026-11-11"}) == of(at_start, at_end)
    assert ids(kind="login_failed") == of(at_end)
    assert ids(organisation_id=str(first.organisation_id)) == of(before, at_start)
    # Without case, and `_` and `%` are ordinary characters.
    assert ids(email="AB_C%D") == of(before, at_start)
    assert ids(email="_") == of(before, at_start)
    assert ids(email="%") == of(before, at_start)
    assert ids(email=" Example.TEST ", kind="login") == of(before, at_start, after)
    assert search(admin, email="nobody")["total"] == 0
    assert ids(to="9999-12-31", **{"from": "0001-01-01"}) == of(before, at_start, at_end, after)


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"from": "2026-11-12", "to": "2026-11-11"}, "to"),
        ({"kind": "run_paused"}, "kind"),
        ({"organisation_id": "nope"}, "organisation_id"),
        ({"from": "12/11/2026"}, "from"),
        ({"cursor": "not-a-cursor"}, "cursor"),
        ({"cursor": "WyIyMDI2LTExLTEyIiwgIm5vIl0="}, "cursor"),
        ({"cursor": "A" * 201}, "cursor"),
        *[({"cursor": cursor}, "cursor") for cursor in NOT_CURSORS],
        ({"email": "a\x00b"}, "email"),
        ({"email": "a" * 321}, "email"),
        ({"cursor": "a\x00"}, "cursor"),
        ({"page_size": 5}, "page_size"),
    ],
)
def test_a_refused_filter(admin: TestClient, body: dict[str, Any], field: str) -> None:
    response = admin.post(SEARCH, json=body)

    assert response.status_code == 422, response.text
    assert [error["field"] for error in response.json()["errors"]] == [field]
    assert_matches_contract(response, SEARCH, "post")


@pytest.mark.parametrize(
    "query",
    [
        {"organisation_id": "nope"},
        {"organisation_id": "a\x00"},
        {"cursor": "nope"},
        {"cursor": NOT_CURSORS[0]},
    ],
)
def test_a_refused_errors_filter(admin: TestClient, query: dict[str, str]) -> None:
    response = admin.get(ERRORS, params=query)

    assert response.status_code == 422, response.text
    assert_matches_contract(response, ERRORS, "get")


def test_pages_never_repeat_or_skip_a_row(
    admin: TestClient, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(logs, "PAGE_SIZE", 3)
    organisation_id = create_organisation(engine)
    user = create_user(engine, organisation_id=organisation_id)
    expected = set()
    for index in range(10):  # equal times across the two tables
        at = NOON + timedelta(minutes=index // 4)
        if index % 2:
            expected.add(str(add_event(engine, "login", at, user)))
        else:
            expected.add(str(add_run(engine, organisation_id, created_at=at)))

    seen: list[str] = []
    cursor = None
    pages = 0
    while True:
        body = search(admin, cursor=cursor, to="2026-11-30")
        seen += [row["id"] for row in body["events"]]
        cursor, pages = body["next_cursor"], pages + 1
        # A row arriving after page 1 is on no later page.
        add_event(engine, "login", utc_now(), user)
        if cursor is None:
            break
        if pages == 1:
            assert body["total"] >= 10

    assert pages == 4
    assert len(seen) == len(set(seen)) and set(seen) == expected


def test_the_log_takes_as_many_queries_for_many_rows_as_for_one(
    admin: TestClient, engine: Engine
) -> None:
    organisation_id = create_organisation(engine)

    def statements(path: str) -> int:
        seen: list[str] = []

        def record(*args: Any) -> None:
            seen.append(args[2])

        event.listen(engine, "before_cursor_execute", record)
        try:
            response = admin.post(path, json={}) if path == SEARCH else admin.get(path)
            assert response.status_code == 200
        finally:
            event.remove(engine, "before_cursor_execute", record)
        return len(seen)

    add_run(engine, organisation_id, "paused")
    one = statements(SEARCH), statements(ERRORS)
    for _ in range(5):
        add_run(engine, create_organisation(engine), "paused")

    assert (statements(SEARCH), statements(ERRORS)) == one


# --- errors ---------------------------------------------------------------------------------


def test_the_list_holds_what_the_counts_count(admin: TestClient, engine: Engine) -> None:
    organisation_id = create_organisation(engine, name="Northwind")
    other = create_organisation(engine)
    now = utc_now()
    failed = add_run(
        engine,
        organisation_id,
        "failed",
        finished_at=now - timedelta(days=1),
        errored_at=now - timedelta(days=1),
        error_code="unexpected",
    )
    old = add_run(engine, organisation_id, "failed", finished_at=now - timedelta(days=8))
    paused = add_run(
        engine,
        organisation_id,
        "paused",
        errored_at=now - timedelta(days=30),
        error_code="configuration_not_approved",
        error_config_id="old-one",
        error_provider="google",
        pause_reason="words",
    )
    unrecorded = add_run(engine, organisation_id, "paused", created_at=now - timedelta(hours=1))
    add_run(engine, organisation_id, "partial", finished_at=now)
    deleted = add_run(engine, organisation_id, "failed", finished_at=now - timedelta(days=2))
    with Session(engine) as db:
        delete_profile(db, deleted, Actor(organisation_id=organisation_id))
    deleted_paused = add_run(engine, organisation_id, "paused")
    with Session(engine) as db:
        delete_profile(db, deleted_paused, Actor(organisation_id=organisation_id))
    elsewhere = add_run(engine, other, "failed", finished_at=now - timedelta(days=3))

    everything = errors(admin)
    filtered = errors(admin, organisation_id=str(organisation_id))

    assert [row["run_id"] for row in everything["errors"]] == [
        str(one) for one in (unrecorded, failed, deleted, elsewhere, paused)
    ]
    assert str(old) not in {row["run_id"] for row in everything["errors"]}
    assert (everything["total"], everything["organisation_name"]) == (5, None)
    assert (filtered["total"], filtered["organisation_name"]) == (4, "Northwind")
    assert filtered["unapproved_paused"] == everything["unapproved_paused"] == 1
    rows = {row["run_id"]: row for row in filtered["errors"]}
    assert rows[str(unrecorded)]["time"] is None
    assert rows[str(unrecorded)]["code"] is None
    assert rows[str(paused)] == {
        "run_id": str(paused),
        "status": "paused",
        "time": rows[str(paused)]["time"],
        "organisation_id": str(organisation_id),
        "organisation_name": "Northwind",
        "provider": "google",
        "config_id": "old-one",
        "code": "configuration_not_approved",
    }
    assert rows[str(paused)]["time"] is not None

    overview = admin.get("/admin/organisations").json()
    assert overview["summary"]["errors_7_days"] == everything["total"]
    row = next(o for o in overview["organisations"] if o["id"] == str(organisation_id))
    assert row["errors_7_days"] == filtered["total"]
    detail = admin.get(f"/admin/organisations/{organisation_id}").json()
    assert detail["errors_7_days"] == filtered["total"]


def test_an_unknown_organisation_has_no_error(admin: TestClient, engine: Engine) -> None:
    add_run(engine, create_organisation(engine), "paused")

    body = errors(admin, organisation_id=str(uuid.uuid4()))

    assert (body["total"], body["errors"], body["organisation_name"]) == (0, [], None)


def test_error_pages_never_repeat_or_skip_a_row(
    admin: TestClient, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(logs, "PAGE_SIZE", 2)
    organisation_id = create_organisation(engine)
    now = utc_now()
    expected = {
        str(add_run(engine, organisation_id, "paused", errored_at=now - timedelta(hours=i // 3)))
        for i in range(5)
    }

    first = errors(admin)
    add_run(engine, organisation_id, "paused", errored_at=utc_now())
    second = errors(admin, cursor=first["next_cursor"])
    third = errors(admin, cursor=second["next_cursor"])

    seen = [row["run_id"] for page in (first, second, third) for row in page["errors"]]
    assert len(seen) == 5 and set(seen) == expected
    assert third["next_cursor"] is None


# --- access and content ---------------------------------------------------------------------


@pytest.mark.parametrize(("method", "path"), [("POST", SEARCH), ("GET", ERRORS)])
def test_both_are_for_administrators(
    client: TestClient, engine: Engine, method: str, path: str
) -> None:
    body: dict[str, Any] = {"json": {}} if method == "POST" else {}

    assert_requires_administrator(client, engine, method, path, **body)

    member = create_session(engine, create_user(engine).id)
    for token in (None, member):
        response = send_with_session(client, method, path, token, **body)
        assert_matches_contract(response, path, method.lower())


def test_neither_holds_supplier_content_a_typed_email_a_key_or_a_hash(
    engine: Engine, settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    client = make_client(settings=replace(settings, instance_mode="hosted"), engine=engine)
    organisation_id = create_organisation(engine)
    member = create_user(engine, organisation_id=organisation_id)
    create_invitation(engine, organisation_id)
    typed = f"{SENTINEL}@unknown.example"
    with caplog.at_level("DEBUG"):
        assert client.post("/auth/login", json={"email": typed, "password": "x"}).status_code == 401
        wrong = {"email": member.email, "password": SENTINEL}
        assert client.post("/auth/login", json=wrong).status_code == 401
        right = {"email": member.email, "password": member.password}
        assert client.post("/auth/login", json=right).status_code == 200
        # Runs started by the member and executed by the worker, ending in each kind of error.
        identity = create_identity(engine, organisation_id, legal_name=f"{SENTINEL} SA")
        failures: list[BaseException] = [
            ProviderCallError(provider="google", config_id="primary", kind="timeout"),
            ProviderConfigurationRefused(provider=None, config_id="old", reason=SENTINEL),
            ValueError(f"{SENTINEL} exception text"),
        ]
        for failure in failures:
            started = client.post("/runs", json={"identity_id": str(identity)})
            assert started.status_code == 202, started.text

            def stage(context: StageContext, error: BaseException = failure) -> None:
                raise error

            work(engine, settings, {name: stage for name in STAGES})
        fill_with_sentinel(engine, organisation_id, member.id)
        with Session(engine) as db:
            db.execute(
                update(ProfileRun)
                .where(ProfileRun.status == "paused")
                .values(pause_reason=f"{SENTINEL} pause")
            )
            db.commit()
        sign_in(client, engine, role="admin")
        caplog.clear()

        searches: list[dict[str, Any]] = [
            {},
            *[{"kind": kind} for kind in ("run", "login", "login_failed")],
            {"organisation_id": str(organisation_id)},
            {"email": member.email},
            {"email": typed},
            {"from": "2026-01-01", "to": "2100-01-01"},
        ]
        answers = [client.post(SEARCH, json=body) for body in searches]
        answers.append(client.get(ERRORS))
        answers.append(client.get(ERRORS, params={"organisation_id": str(organisation_id)}))

    assert [answer.status_code for answer in answers] == [200] * len(answers)
    kinds = {row["kind"] for row in answers[0].json()["events"]}
    assert kinds == {"run", "login", "login_failed"}
    codes = {row["code"] for row in answers[-1].json()["errors"]}
    assert {"provider_timeout", "configuration_not_approved", "unexpected"} <= codes
    with Session(engine) as db:
        secrets = [
            *db.scalars(select(User.password_hash)),
            *db.scalars(select(Invitation.token_hash)),
        ]
    for answer in answers:
        assert SENTINEL.lower() not in answer.text.lower()
        assert not any(secret in answer.text for secret in secrets)
    assert SENTINEL.lower() not in caplog.text.lower()
    assert member.email not in caplog.text
