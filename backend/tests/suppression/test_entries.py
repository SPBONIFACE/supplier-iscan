"""#46 Part A: adding, listing, removing suppression entries and their history.

Invented names and domains only.
"""

import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, insert, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.crawl import DatabaseSuppressionList
from app.db import Database, utc_now
from app.models import SuppressionEntry
from app.suppression.routes import _ADD_LOCK, ALREADY_LISTED
from tests.admin_support import assert_requires_administrator, sign_in
from tests.support import make_client

PATH = "/admin/suppression-entries"
NAME = "Orla Quennevic"
DOMAIN = "forum-usinage.example"


def add(client: TestClient, kind: str, value: str, reason: str = "Objection, ref. T-001") -> Any:
    return client.post(PATH, json={"kind": kind, "value": value, "reason": reason})


def remove(client: TestClient, entry_id: str, reason: str = "Added by mistake") -> Any:
    return client.request("DELETE", f"{PATH}/{entry_id}", json={"reason": reason})


def stored(engine: Engine) -> list[SuppressionEntry]:
    with Session(engine) as db:
        return list(db.scalars(select(SuppressionEntry).order_by(SuppressionEntry.created_at)))


# Adding


def test_an_administrator_adds_an_entry_with_who_and_when(
    client: TestClient, engine: Engine
) -> None:
    admin = sign_in(client, engine, role="admin")
    before = utc_now()

    response = add(client, "person_name", f"  {NAME}  ", "  Rights request, ref. T-002 ")

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["kind"] == "person_name" and body["value"] == NAME
    assert body["reason"] == "Rights request, ref. T-002"
    assert body["added_by"] == str(admin.id) and body["added_by_email"] == admin.email
    (entry,) = stored(engine)
    assert str(entry.id) == body["id"]
    assert entry.added_by == admin.id and entry.removed_at is None
    assert entry.requested_at is not None and entry.requested_at >= before


def test_a_domain_is_stored_normalised_and_its_idna_twin_is_a_duplicate(
    client: TestClient, engine: Engine
) -> None:
    sign_in(client, engine, role="admin")

    first = add(client, "domain", "https://WWW.Bücher.example/x")
    second = add(client, "domain", "xn--bcher-kva.example")

    assert first.status_code == 201 and first.json()["value"] == "xn--bcher-kva.example"
    assert second.status_code == 409 and second.json() == {"detail": ALREADY_LISTED}
    assert [entry.value for entry in stored(engine)] == ["xn--bcher-kva.example"]


def test_a_name_is_a_duplicate_ignoring_case_accents_and_spacing(
    client: TestClient, engine: Engine
) -> None:
    sign_in(client, engine, role="admin")

    assert add(client, "person_name", "Maëlle Ternier").status_code == 201
    assert add(client, "person_name", "  MAELLE   ternier ").status_code == 409
    assert add(client, "person_name", "Maëlle Terniers").status_code == 201
    # The same text as a domain entry is another kind: no conflict with a name.
    assert add(client, "domain", "ternier.example").status_code == 201
    assert add(client, "person_name", "ternier.example").status_code == 201


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"kind": "person_name", "value": "", "reason": "r"}, "value"),
        ({"kind": "person_name", "value": "   ", "reason": "r"}, "value"),
        ({"kind": "person_name", "value": NAME, "reason": ""}, "reason"),
        ({"kind": "person_name", "value": NAME, "reason": "  "}, "reason"),
        ({"kind": "person_name", "value": NAME}, "reason"),
        ({"kind": "person_name", "value": "x" * 301, "reason": "r"}, "value"),
        ({"kind": "person_name", "value": NAME, "reason": "r" * 501}, "reason"),
        ({"kind": "domain", "value": "not a domain", "reason": "r"}, "value"),
        ({"kind": "domain", "value": "192.0.2.10", "reason": "r"}, "value"),
        ({"kind": "email", "value": NAME, "reason": "r"}, "kind"),
        ({"kind": "domain", "value": DOMAIN, "reason": "r", "extra": 1}, "extra"),
    ],
)
def test_an_invalid_entry_answers_422_without_echoing_the_value(
    client: TestClient, engine: Engine, body: dict[str, Any], field: str
) -> None:
    sign_in(client, engine, role="admin")

    response = client.post(PATH, json=body)

    assert response.status_code == 422, response.text
    assert field in {error["field"] for error in response.json()["errors"]}
    value = str(body.get("value", ""))
    assert value.strip() == "" or value not in response.text
    assert stored(engine) == []


def test_the_longest_values_are_accepted(client: TestClient, engine: Engine) -> None:
    sign_in(client, engine, role="admin")

    response = add(client, "person_name", "N" * 300, "R" * 500)

    assert response.status_code == 201, response.text


def test_two_administrators_adding_the_same_value_at_once_get_one_201_and_one_409(
    engine: Engine, settings: Settings
) -> None:
    clients = [make_client(settings=settings, engine=engine) for _ in range(2)]
    for client in clients:
        sign_in(client, engine, role="admin")
    barrier = threading.Barrier(2)

    def send(client: TestClient) -> int:
        barrier.wait()
        return int(add(client, "domain", "race.annuaire.example").status_code)

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = sorted(pool.map(send, clients))

    assert statuses == [201, 409]
    assert len(stored(engine)) == 1


def test_an_addition_waits_for_a_concurrent_one_and_then_sees_it(
    client: TestClient, engine: Engine
) -> None:
    """The deterministic form of the race: while another transaction holds the addition lock and
    inserts the same value, the request waits; once that transaction commits, it answers 409."""
    sign_in(client, engine, role="admin")
    with engine.connect() as other, ThreadPoolExecutor(max_workers=1) as pool:
        other.execute(select(func.pg_advisory_xact_lock(_ADD_LOCK)))
        other.execute(
            insert(SuppressionEntry).values(
                id=uuid.uuid4(), kind="domain", value="race.annuaire.example"
            )
        )
        pending = pool.submit(add, client, "domain", "https://race.annuaire.example/")
        time.sleep(0.5)
        assert not pending.done()  # held by the lock
        other.commit()
        response = pending.result(timeout=10)

    assert response.status_code == 409


# Access


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", PATH, None),
        ("POST", PATH, {"kind": "domain", "value": DOMAIN, "reason": "r"}),
        ("GET", f"{PATH}/history", None),
        ("DELETE", f"{PATH}/{uuid.uuid4()}", {"reason": "r"}),
    ],
)
def test_every_entry_endpoint_is_for_administrators(
    client: TestClient, engine: Engine, method: str, path: str, body: dict[str, str] | None
) -> None:
    kwargs = {"json": body} if body is not None else {}
    assert_requires_administrator(client, engine, method, path, **kwargs)


# Listing


def test_the_list_shows_active_entries_newest_first(client: TestClient, engine: Engine) -> None:
    admin = sign_in(client, engine, role="admin")
    now = utc_now()
    with Session(engine) as db:
        db.add_all(
            [
                SuppressionEntry(
                    kind="domain",
                    value="old.example",
                    reason="r1",
                    requested_at=now - timedelta(days=2),
                    added_by=admin.id,
                ),
                SuppressionEntry(
                    kind="person_name",
                    value=NAME,
                    reason="r2",
                    requested_at=now - timedelta(days=1),
                    added_by=admin.id,
                ),
                SuppressionEntry(
                    kind="domain",
                    value="removed.example",
                    reason="r3",
                    requested_at=now,
                    removed_at=now,
                ),
            ]
        )
        db.commit()

    items = client.get(PATH).json()["items"]

    assert [item["value"] for item in items] == [NAME, "old.example"]
    assert {item["added_by_email"] for item in items} == {admin.email}


def test_the_list_is_empty_without_entries(client: TestClient, engine: Engine) -> None:
    sign_in(client, engine, role="admin")
    assert client.get(PATH).json() == {"items": []}


# Removing and history


def test_removal_records_who_when_and_why(client: TestClient, engine: Engine) -> None:
    sign_in(client, engine, role="admin")
    entry_id = add(client, "person_name", NAME).json()["id"]
    remover = sign_in(client, engine, role="admin")

    response = remove(client, entry_id, "  Added by mistake ")

    assert response.status_code == 204 and response.content == b""
    (entry,) = stored(engine)
    assert entry.removed_by == remover.id and entry.removal_reason == "Added by mistake"
    assert entry.removed_at is not None
    assert client.get(PATH).json() == {"items": []}


@pytest.mark.parametrize("reason", ["", "   ", None, "r" * 501])
def test_removal_without_a_valid_reason_answers_422(
    client: TestClient, engine: Engine, reason: str | None
) -> None:
    sign_in(client, engine, role="admin")
    entry_id = add(client, "domain", DOMAIN).json()["id"]
    body = {} if reason is None else {"reason": reason}

    response = client.request("DELETE", f"{PATH}/{entry_id}", json=body)

    assert response.status_code == 422
    assert stored(engine)[0].removed_at is None


def test_removing_an_unknown_or_already_removed_entry_answers_404(
    client: TestClient, engine: Engine
) -> None:
    sign_in(client, engine, role="admin")
    entry_id = add(client, "domain", DOMAIN).json()["id"]
    assert remove(client, entry_id).status_code == 204

    assert remove(client, entry_id).status_code == 404
    assert remove(client, str(uuid.uuid4())).status_code == 404
    assert remove(client, "not-a-uuid").status_code == 404


def test_the_history_lists_additions_and_removals_newest_first(
    client: TestClient, engine: Engine
) -> None:
    first_admin = sign_in(client, engine, role="admin")
    domain_id = add(client, "domain", DOMAIN, "Takedown, ref. T-010").json()["id"]
    name_id = add(client, "person_name", NAME, "Objection, ref. T-011").json()["id"]
    second_admin = sign_in(client, engine, role="admin")
    assert remove(client, domain_id, "Owner withdrew the request").status_code == 204

    items = client.get(f"{PATH}/history").json()["items"]

    assert [(item["entry_id"], item["action"]) for item in items] == [
        (domain_id, "removed"),
        (name_id, "added"),
        (domain_id, "added"),
    ]
    removal, name_added, domain_added = items
    assert removal["by_email"] == second_admin.email
    assert removal["reason"] == "Owner withdrew the request"
    assert name_added["by_email"] == domain_added["by_email"] == first_admin.email
    assert domain_added["reason"] == "Takedown, ref. T-010" and domain_added["kind"] == "domain"
    assert removal["at"] >= name_added["at"] >= domain_added["at"]


def test_a_removed_value_can_be_added_again(client: TestClient, engine: Engine) -> None:
    sign_in(client, engine, role="admin")
    entry_id = add(client, "person_name", NAME).json()["id"]
    assert remove(client, entry_id).status_code == 204

    again = add(client, "person_name", NAME.upper())

    assert again.status_code == 201 and again.json()["id"] != entry_id
    assert len(client.get(f"{PATH}/history").json()["items"]) == 3


def test_a_removed_domain_may_be_crawled_by_later_runs(client: TestClient, engine: Engine) -> None:
    sign_in(client, engine, role="admin")
    suppression = DatabaseSuppressionList(Database(None, engine))
    entry_id = add(client, "domain", "https://www.Bücher.example/").json()["id"]
    assert suppression.is_suppressed("shop.bücher.example")
    assert suppression.is_suppressed("xn--bcher-kva.example")

    assert remove(client, entry_id).status_code == 204

    assert not suppression.is_suppressed("shop.bücher.example")
    assert not suppression.is_suppressed("xn--bcher-kva.example")


def test_removal_queues_no_job_and_changes_nothing_else(client: TestClient, engine: Engine) -> None:
    from app.models import Job

    sign_in(client, engine, role="admin")
    entry_id = add(client, "person_name", NAME).json()["id"]
    with Session(engine) as db:
        jobs_before = db.scalar(select(func.count()).select_from(Job))

    assert remove(client, entry_id).status_code == 204

    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(Job)) == jobs_before


# Logs


def test_entry_values_and_reasons_never_reach_the_logs(
    client: TestClient, engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    sign_in(client, engine, role="admin")
    reason = "Objection of Quennevic, ref. T-099"

    name_id = add(client, "person_name", NAME, reason).json()["id"]
    add(client, "person_name", NAME.lower(), reason)  # 409
    domain_id = add(client, "domain", f"https://{DOMAIN}/", reason).json()["id"]
    add(client, "domain", "not a domain at all", reason)  # 422
    client.get(PATH)
    client.get(f"{PATH}/history")
    remove(client, name_id, "Withdrawn by Quennevic")
    remove(client, domain_id, "Withdrawn by Quennevic")

    text = caplog.text
    assert name_id in text  # the log does name the entry, by id
    for secret in (NAME, "Quennevic", DOMAIN, "forum-usinage", "not a domain at all", "T-099"):
        assert secret.lower() not in text.lower(), secret
