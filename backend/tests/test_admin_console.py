"""The administrator console, organisations (#48, part 1): creation with a first invitation, the
overview, the detail, the invitation refusals, and no supplier content anywhere in it."""

import io
import uuid
import zipfile
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event, func, select, update
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import utc_now
from app.models import (
    AssessmentItem,
    BuyerInput,
    DataDeletionRequest,
    Fact,
    IdentitySession,
    Invitation,
    LlmUsage,
    Organisation,
    ProfileRun,
    RunFailure,
    Source,
    SupplierIdentity,
    User,
)
from tests.activation.support import (
    activate,
    organisation_member,
    publish_organisation_documents,
)
from tests.admin_support import assert_requires_administrator, sign_in
from tests.auth_support import send_with_session
from tests.contract.test_auth_contract import assert_matches_contract
from tests.factories import create_invitation, create_organisation, create_session, create_user
from tests.runs_support import add_usage, create_run
from tests.support import make_client

LIST = "/admin/organisations"
ITEM = "/admin/organisations/{id}"
INVITATIONS = "/admin/organisations/{id}/invitations"
SENTINEL = "Sentinelzqx"
EMAIL = "first@example.test"


@pytest.fixture
def admin(client: TestClient, engine: Engine) -> TestClient:
    sign_in(client, engine, role="admin")
    return client


@pytest.fixture
def hosted(engine: Engine, settings: Settings) -> Iterator[TestClient]:
    client = make_client(settings=replace(settings, instance_mode="hosted"), engine=engine)
    sign_in(client, engine, role="admin")
    yield client


def count(engine: Engine, model: type) -> int:
    with Session(engine) as db:
        return db.scalar(select(func.count()).select_from(model)) or 0


def set_run(engine: Engine, run_id: uuid.UUID, **values: Any) -> None:
    with Session(engine) as db:
        db.execute(update(ProfileRun).where(ProfileRun.id == run_id).values(**values))
        db.commit()


def row(client: TestClient, organisation_id: uuid.UUID) -> dict[str, Any]:
    rows = client.get(LIST).json()["organisations"]
    return next(one for one in rows if one["id"] == str(organisation_id))


def invite(client: TestClient, organisation_id: uuid.UUID, email: str) -> Any:
    return client.post(f"{LIST}/{organisation_id}/invitations", json={"email": email})


# --- create ---------------------------------------------------------------------------------


def test_an_organisation_is_created_with_its_first_invitation(
    hosted: TestClient, engine: Engine
) -> None:
    response = hosted.post(
        LIST, json={"name": "Northwind", "invitation_email": "  First@Example.test "}
    )

    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"
    assert_matches_contract(response, LIST, "post")
    invitation = response.json()["invitation"]
    assert invitation["email"] == EMAIL
    assert "/invitations#" in invitation["link"]
    assert invitation["organisation_id"] == response.json()["id"]
    assert count(engine, Invitation) == 1


def test_without_an_email_there_is_no_invitation(admin: TestClient, engine: Engine) -> None:
    response = admin.post(LIST, json={"name": "Northwind"})

    assert response.json()["invitation"] is None
    assert_matches_contract(response, LIST, "post")
    assert count(engine, Invitation) == 0


@pytest.mark.parametrize("email", ["", "  ", "no-at-sign", "a@b", "x" * 320 + "@example.test"])
def test_a_refused_email_creates_nothing(admin: TestClient, engine: Engine, email: str) -> None:
    before = count(engine, Organisation)

    response = admin.post(LIST, json={"name": "Northwind", "invitation_email": email})

    assert response.status_code == 422, response.text
    assert [error["field"] for error in response.json()["errors"]] == ["invitation_email"]
    assert (count(engine, Organisation), count(engine, Invitation)) == (before, 0)


@pytest.mark.parametrize("elsewhere", [True, False])
def test_an_email_with_an_account_creates_nothing(
    admin: TestClient, engine: Engine, elsewhere: bool
) -> None:
    organisation_id = None if elsewhere else create_organisation(engine)
    create_user(engine, email=EMAIL, organisation_id=organisation_id)
    before = count(engine, Organisation)

    response = admin.post(LIST, json={"name": "Northwind", "invitation_email": EMAIL.upper()})

    assert response.status_code == 409
    assert response.json() == {
        "detail": "An account already exists for this email.",
        "reason": "email_has_account",
    }
    assert_matches_contract(response, LIST, "post")
    assert (count(engine, Organisation), count(engine, Invitation)) == (before, 0)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Northwind", "  nORTHWIND "),
        ("Société Générale", "SOCIÉTÉ GÉNÉRALE"),
        ("株式会社テスト", "株式会社テスト"),
    ],
)
def test_a_name_in_use_is_refused(
    admin: TestClient, engine: Engine, first: str, second: str
) -> None:
    assert admin.post(LIST, json={"name": first}).status_code == 201
    before = count(engine, Organisation)

    response = admin.post(LIST, json={"name": second, "invitation_email": EMAIL})

    assert response.status_code == 422
    assert response.json()["errors"] == [
        {"field": "name", "message": "An organisation with this name already exists."}
    ]
    assert (count(engine, Organisation), count(engine, Invitation)) == (before, 0)


def test_two_creations_of_one_name_at_once_leave_one(admin: TestClient, engine: Engine) -> None:
    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(lambda _: admin.post(LIST, json={"name": "Twice"}), range(4)))

    assert sorted(answer.status_code for answer in answers) == [201, 422, 422, 422]


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"name": "North\x00wind"}, "name"),
        ({"name": "Northwind", "invitation_email": "a\x00@example.test"}, "invitation_email"),
    ],
)
def test_a_nul_character_is_refused_on_its_field(
    admin: TestClient, engine: Engine, body: dict[str, str], field: str
) -> None:
    before = count(engine, Organisation)

    response = admin.post(LIST, json=body)

    assert response.status_code == 422, response.text
    assert [error["field"] for error in response.json()["errors"]] == [field]
    assert_matches_contract(response, LIST, "post")
    assert (count(engine, Organisation), count(engine, Invitation)) == (before, 0)


def test_a_nul_character_in_an_invitation_email_is_refused(
    admin: TestClient, engine: Engine
) -> None:
    organisation_id = create_organisation(engine)

    response = invite(admin, organisation_id, "a\x00@example.test")

    assert response.status_code == 422, response.text
    assert [error["field"] for error in response.json()["errors"]] == ["email"]
    assert_matches_contract(response, INVITATIONS, "post")
    assert count(engine, Invitation) == 0


# --- invitation refusals ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("reason", "members", "seats"),
    [("seat_limit_reached", 2, 2), ("seat_limit_reached", 3, 2)],
)
def test_no_invitation_when_the_seats_are_taken(
    admin: TestClient, engine: Engine, reason: str, members: int, seats: int
) -> None:
    organisation_id = create_organisation(engine, seat_limit=seats)
    for _ in range(members):
        create_user(engine, organisation_id=organisation_id)

    response = invite(admin, organisation_id, EMAIL)

    assert (response.status_code, response.json()["reason"]) == (409, reason)
    assert_matches_contract(response, INVITATIONS, "post")
    assert count(engine, Invitation) == 0


def test_a_pending_invitation_blocks_a_second_one_for_the_same_organisation(
    admin: TestClient, engine: Engine
) -> None:
    organisation_id, other = create_organisation(engine), create_organisation(engine)
    first = invite(admin, organisation_id, EMAIL)

    again = invite(admin, organisation_id, EMAIL.upper())

    assert first.status_code == 201
    assert first.headers["cache-control"] == "no-store"
    assert (again.status_code, again.json()["reason"]) == (409, "invitation_pending")
    assert_matches_contract(again, INVITATIONS, "post")
    assert invite(admin, other, EMAIL).status_code == 201


@pytest.mark.parametrize("state", ["used_at", "revoked_at", "expires_at"])
def test_an_invitation_that_is_over_blocks_nothing(
    admin: TestClient, engine: Engine, state: str
) -> None:
    organisation_id = create_organisation(engine)
    create_invitation(engine, organisation_id, EMAIL, **{state: utc_now() - timedelta(minutes=1)})

    assert invite(admin, organisation_id, EMAIL).status_code == 201


def test_a_double_submit_creates_one_invitation(admin: TestClient, engine: Engine) -> None:
    organisation_id = create_organisation(engine)

    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(lambda _: invite(admin, organisation_id, EMAIL), range(4)))

    assert sorted(answer.status_code for answer in answers) == [201, 409, 409, 409]
    assert count(engine, Invitation) == 1


# --- overview -------------------------------------------------------------------------------


def test_an_organisation_with_nothing_has_real_zeros(admin: TestClient, engine: Engine) -> None:
    organisation_id = create_organisation(engine)

    one = row(admin, organisation_id)

    assert (one["member_count"], one["profiles_used"], one["errors_7_days"]) == (0, 0, 0)
    assert (one["llm_cost_month_eur"], one["access_ended"]) == ("0", False)


def test_the_overview_counts_usage_cost_and_errors(engine: Engine, settings: Settings) -> None:
    client = make_client(
        settings=replace(settings, monthly_spend_cap_eur=Decimal("100")), engine=engine
    )
    sign_in(client, engine, role="admin")
    ended = create_organisation(engine, access_ends_at=utc_now() - timedelta(seconds=1))
    create_user(engine, organisation_id=ended)
    now = utc_now()
    failed = create_run(engine, ended, status="failed", enqueue=False)
    set_run(engine, failed, finished_at=now - timedelta(days=6), counts_against_quota=False)
    old = create_run(engine, ended, status="failed", enqueue=False)
    set_run(engine, old, finished_at=now - timedelta(days=8))
    create_run(engine, ended, status="paused", enqueue=False)
    create_run(engine, ended, status="insufficient_sources", enqueue=False)
    before_month = create_run(engine, ended, status="completed", enqueue=False)
    set_run(engine, before_month, created_at=now - timedelta(days=40))
    add_usage(engine, ended, failed, cost="0.25")
    add_usage(engine, ended, old, cost="3")
    with Session(engine) as db:
        # The two rows of `old` were billed last month: in the total, not in the month.
        db.execute(
            update(LlmUsage)
            .where(LlmUsage.run_id == old)
            .values(created_at=now - timedelta(days=40))
        )
        db.commit()

    response = client.get(LIST)
    detail = client.get(f"{LIST}/{ended}")

    assert_matches_contract(response, LIST, "get")
    one = row(client, ended)
    assert one["access_ended"] is True
    assert (one["member_count"], one["profiles_used"], one["errors_7_days"]) == (1, 4, 2)
    assert Decimal(one["llm_cost_month_eur"]) == Decimal("0.5")
    summary = response.json()["summary"]
    assert Decimal(summary["llm_cost_month_eur"]) == Decimal("0.5")
    assert Decimal(summary["monthly_cap_eur"]) == 100
    assert summary["runs_month"] == 4
    assert summary["insufficient_sources_month"] == 1
    assert summary["errors_7_days"] == 2
    assert Decimal(detail.json()["llm_cost_total_eur"]) == Decimal("6.5")


def test_no_cap_is_null(admin: TestClient) -> None:
    assert admin.get(LIST).json()["summary"]["monthly_cap_eur"] is None


def test_the_overview_uses_as_many_queries_for_many_organisations_as_for_one(
    admin: TestClient, engine: Engine
) -> None:
    def statements() -> int:
        seen: list[str] = []

        def record(*args: Any) -> None:
            seen.append(args[2])

        event.listen(engine, "before_cursor_execute", record)
        try:
            assert admin.get(LIST).status_code == 200
        finally:
            event.remove(engine, "before_cursor_execute", record)
        return len(seen)

    one = statements()
    for _ in range(5):
        create_user(engine)

    assert statements() == one


# --- detail ---------------------------------------------------------------------------------


def test_the_detail_lists_invitations_members_and_the_latest_deletion(
    admin: TestClient, engine: Engine
) -> None:
    organisation_id = create_organisation(engine)
    past = utc_now() - timedelta(minutes=1)
    create_invitation(engine, organisation_id, "used@example.test", used_at=past, revoked_at=past)
    create_invitation(
        engine, organisation_id, "revoked@example.test", revoked_at=past, expires_at=past
    )
    expired = create_invitation(engine, organisation_id, "expired@example.test", expires_at=past)
    create_invitation(engine, organisation_id, "pending@example.test")
    member = create_user(engine, organisation_id=organisation_id)
    with Session(engine) as db:
        db.add(
            DataDeletionRequest(
                organisation_id=organisation_id,
                status="completed",
                requested_at=past,
                completed_at=past,
            )
        )
        db.commit()

    response = admin.get(f"{LIST}/{organisation_id}")

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert_matches_contract(response, ITEM, "get")
    body = response.json()
    assert [(i["email"].split("@")[0], i["status"]) for i in body["invitations"]] == [
        ("pending", "pending"),
        ("expired", "expired"),
        ("revoked", "revoked"),
        ("used", "used"),
    ]
    assert body["members"] == [
        {"id": str(member.id), "email": member.email, "role": "member", "last_login_at": None}
    ]
    assert body["data_deletion"]["status"] == "completed"
    # An expired invitation can still be revoked (the page may be out of date).
    assert admin.delete(f"/admin/invitations/{expired.id}").status_code == 204


@pytest.mark.parametrize("unknown", [str(uuid.uuid4()), "not-an-id"])
def test_an_unknown_organisation_is_not_found(admin: TestClient, unknown: str) -> None:
    response = admin.get(f"{LIST}/{unknown}")

    assert response.status_code == 404
    assert_matches_contract(response, ITEM, "get")


def test_the_detail_is_for_administrators(client: TestClient, engine: Engine) -> None:
    organisation_id = create_organisation(engine)

    assert_requires_administrator(client, engine, "GET", f"{LIST}/{organisation_id}")

    member = create_user(engine)
    refused = send_with_session(
        client, "GET", f"{LIST}/{organisation_id}", create_session(engine, member.id)
    )
    assert_matches_contract(refused, ITEM, "get")
    assert_matches_contract(
        send_with_session(client, "GET", f"{LIST}/{organisation_id}", None), ITEM, "get"
    )


# --- no supplier content ----------------------------------------------------------------------


def fill_with_sentinel(engine: Engine, organisation_id: uuid.UUID, user_id: uuid.UUID) -> None:
    run_id = create_run(
        engine, organisation_id, legal_name=f"{SENTINEL} SA", status="failed", enqueue=False
    )
    now = utc_now()
    set_run(engine, run_id, error=f"{SENTINEL} error", finished_at=now)
    owned: dict[str, Any] = {"organisation_id": organisation_id, "run_id": run_id}
    url = f"https://{SENTINEL}.example/about"
    with Session(engine) as db:
        db.execute(
            update(SupplierIdentity)
            .where(SupplierIdentity.organisation_id == organisation_id)
            .values(website=url)
        )
        db.add_all(
            [
                Fact(
                    **owned,
                    section="company_overview",
                    field="legal_form",
                    status="proposed",
                    value=f"{SENTINEL} value",
                    quote=f"{SENTINEL} quote",
                    source_url=url,
                    source_type="supplier_claim",
                    publisher=f"{SENTINEL}.example",
                    fetched_at=now,
                ),
                Source(
                    **owned,
                    url=url,
                    fetched_at=now,
                    content_type="text/html",
                    redacted_text=f"{SENTINEL} source text",
                ),
                AssessmentItem(
                    **owned,
                    position=0,
                    kind="strength",
                    text=f"{SENTINEL} statement",
                    provider="google",
                    model_id="model-1",
                    model_version="1",
                    prompt_id="assessment",
                    prompt_version="1",
                    generated_at=now,
                    status="ai_draft",
                ),
                BuyerInput(**owned, field="notes", text=f"{SENTINEL} input", updated_at=now),
                BuyerInput(
                    **owned, field="buyer_context", text=f"{SENTINEL} context", updated_at=now
                ),
                BuyerInput(
                    **owned, field="fit_criteria", text=f"{SENTINEL} criteria", updated_at=now
                ),
                IdentitySession(
                    organisation_id=organisation_id,
                    name=f"{SENTINEL} SA",
                    hints={},
                    profile_language="en",
                    ui_language="en",
                    transcript=[{"text": f"{SENTINEL} chat"}],
                    candidates=[],
                    registries={},
                ),
                RunFailure(
                    **owned,
                    position=0,
                    url=url,
                    strategy="http",
                    kind="blocked",
                    message=f"{SENTINEL} failure",
                ),
            ]
        )
        db.commit()
    add_usage(engine, organisation_id, run_id)


def test_no_console_answer_holds_supplier_content_or_a_hash(
    hosted: TestClient, engine: Engine
) -> None:
    # A real activation, so that the accepted package is built.
    documents = publish_organisation_documents(hosted, engine)
    member, token = organisation_member(engine)
    assert activate(hosted, token, documents).status_code == 201
    organisation_id = member.organisation_id
    pending = create_invitation(engine, organisation_id)
    fill_with_sentinel(engine, organisation_id, member.id)
    sign_in(hosted, engine, role="admin")
    base = f"{LIST}/{organisation_id}"
    later = (datetime.now(UTC) + timedelta(days=30)).isoformat()

    package = hosted.get(f"{base}/acceptance-package")
    answers = [
        hosted.get(LIST),
        hosted.get(base),
        hosted.post(LIST, json={"name": "Another", "invitation_email": "n@example.test"}),
        hosted.post(f"{base}/invitations", json={"email": "m@example.test"}),
        hosted.post(f"{base}/invitations", json={"email": "m@example.test"}),
        hosted.delete(f"/admin/invitations/{pending.id}"),
        hosted.patch(base, json={"access_ends_at": later}),
        hosted.get(f"{base}/acceptances"),
    ]

    assert [a.status_code for a in answers] == [200, 200, 201, 201, 409, 204, 200, 200]
    assert package.status_code == 200, package.text
    with Session(engine) as db:
        secrets = [
            *db.scalars(select(User.password_hash)),
            *db.scalars(select(Invitation.token_hash)),
        ]
    with zipfile.ZipFile(io.BytesIO(package.content)) as archive:
        files = {name: archive.read(name).decode("utf-8", "replace") for name in archive.namelist()}
    assert "acceptance.json" in files
    assert len(files) == 3
    texts = [(str(answer.request.url), answer.text) for answer in answers]
    texts += [(name, f"{name} {content}") for name, content in files.items()]
    for where, content in texts:
        assert SENTINEL.lower() not in content.lower(), where
        assert not any(secret in content for secret in secrets), where
