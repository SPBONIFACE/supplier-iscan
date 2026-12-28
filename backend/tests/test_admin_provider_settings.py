"""The provider settings endpoints, their change record in the usage log, and /health (#48)."""

import logging
import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError

from app.config import Settings
from app.db import DatabaseUnavailable
from app.main import create_app
from app.organisations import logs
from app.providers import KEY_SETTINGS, Providers
from app.providers.choice import latest_settings
from tests.admin_support import assert_requires_administrator, sign_in
from tests.auth_support import send_with_session
from tests.contract.test_auth_contract import assert_matches_contract
from tests.factories import create_organisation, create_session, create_user
from tests.provider_settings_support import (
    ENVIRON,
    build_providers,
    changes_of,
    configs,
    settings_catalogue,
)
from tests.providers.support import SENTINEL_KEY, config
from tests.runs_support import create_run
from tests.support import BASE_URL, LOCAL_ORIGIN, make_client
from tests.telemetry.conftest import Recording, recording

__all__ = ["recording"]  # the fixture of the telemetry tests
CONFIGS = "/admin/provider-configs"
SETTINGS = "/admin/provider-settings"
SEARCH = "/admin/usage-events/search"


@pytest.fixture
def providers(engine: Engine) -> Providers:
    return build_providers(engine)


@pytest.fixture
def client(engine: Engine, settings: Settings, providers: Providers) -> TestClient:
    return make_client(settings=settings, engine=engine, providers=providers)


@pytest.fixture
def admin(client: TestClient, engine: Engine) -> Iterator[TestClient]:
    sign_in(client, engine, role="admin")
    yield client


def read(client: TestClient, path: str = SETTINGS) -> dict[str, Any]:
    response = client.get(path)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert_matches_contract(response, path, "get")
    body: dict[str, Any] = response.json()
    return body


def save(client: TestClient, retrieval: str | None, structuring: str | None) -> Any:
    response = client.put(SETTINGS, json={"retrieval": retrieval, "structuring": structuring})
    assert_matches_contract(response, SETTINGS, "put")
    return response


def saved(client: TestClient, retrieval: str | None, structuring: str | None) -> dict[str, Any]:
    response = save(client, retrieval, structuring)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    body: dict[str, Any] = response.json()
    return body


def search(client: TestClient, **filters: Any) -> dict[str, Any]:
    response = client.post(SEARCH, json=filters)
    assert response.status_code == 200, response.text
    assert_matches_contract(response, SEARCH, "post")
    body: dict[str, Any] = response.json()
    return body


# --- the configurations and the choice ------------------------------------------------------


def test_every_configuration_is_listed_with_why_it_cannot_be_used(
    engine: Engine, settings: Settings
) -> None:
    environ = {**ENVIRON, "MISTRAL_API_KEY": "   "}  # blank is not set
    client = make_client(
        settings=settings, engine=engine, providers=build_providers(engine, environ=environ)
    )
    sign_in(client, engine, role="admin")

    body = read(client, CONFIGS)

    reasons = {
        (item["id"], role["role"]): role["unusable"]
        for item in body["configs"]
        for role in item["roles"]
    }
    assert reasons[("structurer", "structuring")] == []
    assert reasons[("claude", "retrieval")] == reasons[("claude", "structuring")] == []
    assert reasons[("off", "retrieval")] == ["disabled"]
    assert reasons[("unverified", "structuring")] == ["not_verified"]
    assert reasons[("keyless", "structuring")] == ["key_not_set"]
    assert reasons[("mistral-chat", "structuring")] == ["key_not_set"]
    assert reasons[("no-adapter", "retrieval")] == ["key_not_set", "no_adapter"]
    assert ("mistral-chat", "retrieval") not in reasons
    first = body["configs"][0]
    assert first == {
        "id": "structurer",
        "provider": "google",
        "api": "generate_content",
        "model_id": "model-1",
        "endpoint": "https://provider.example.test",
        "training_setting": "no training on API data (test)",
        "retention": "30 days (test)",
        "region": "EU (test)",
        "transfer_mechanism": "none (test)",
        "verified_at": "2026-10-20T00:00:00Z",
        "enabled": True,
        "key_setting": "GEMINI_API_KEY",
        "roles": first["roles"],
    }
    assert {key["name"]: key["present"] for key in body["key_settings"]} == {
        "ANTHROPIC_API_KEY": True,
        "GEMINI_API_KEY": True,
        "OPENAI_API_KEY": False,
        "MISTRAL_API_KEY": False,
        "PERPLEXITY_API_KEY": True,
    }


def test_the_example_file_with_everything_disabled(engine: Engine, settings: Settings) -> None:
    client = make_client(settings=settings, engine=engine)  # the shipped example, no key
    sign_in(client, engine, role="admin")

    body = read(client, CONFIGS)
    chosen = read(client)

    assert all(role["unusable"] for item in body["configs"] for role in item["roles"])
    assert chosen["structuring"]["unusable"] == ["disabled", "not_verified", "key_not_set"]


def test_without_a_choice_the_default_applies(admin: TestClient) -> None:
    body = read(admin)

    assert body["retrieval"] == {
        "config_id": None,
        "default_config_id": "searcher",
        "effective_config_id": "searcher",
        "updated_by_email": None,
        "updated_at": None,
        "unusable": [],
    }
    assert body["structuring"]["effective_config_id"] == "structurer"


def test_save_choose_the_default_explicitly_and_reset(client: TestClient, engine: Engine) -> None:
    administrator = sign_in(client, engine, role="admin")

    body = saved(client, "claude", "structurer")

    assert body == read(client)
    assert body["retrieval"]["config_id"] == "claude"
    assert body["retrieval"]["updated_by_email"] == administrator.email
    assert body["retrieval"]["updated_at"] is not None
    # The default chosen explicitly is a choice, unlike null.
    assert body["structuring"]["config_id"] == "structurer"
    assert changes_of(engine) == [
        ("retrieval", None, "claude"),
        ("structuring", None, "structurer"),
    ]

    saved(client, "claude", "structurer")  # a double submit writes nothing
    assert len(changes_of(engine)) == 2

    reset = saved(client, None, "structurer")
    assert reset["retrieval"]["config_id"] is None
    assert reset["retrieval"]["updated_by_email"] is None
    assert changes_of(engine)[2:] == [("retrieval", "claude", None)]


def test_an_explicit_choice_survives_a_change_of_default(
    engine: Engine, settings: Settings, admin: TestClient
) -> None:
    saved(admin, None, "structurer")
    changed = build_providers(engine, settings_catalogue(structuring="claude"))

    assert changed.selected("structuring") == "structurer"
    assert changed.selected("retrieval") == "searcher"


def test_a_reset_succeeds_when_the_default_is_unusable(engine: Engine, settings: Settings) -> None:
    providers = build_providers(engine, settings_catalogue(retrieval="off"))
    client = make_client(settings=settings, engine=engine, providers=providers)
    sign_in(client, engine, role="admin")
    saved(client, "claude", None)

    body = saved(client, None, None)

    assert body["retrieval"]["effective_config_id"] == "off"
    assert body["retrieval"]["unusable"] == ["disabled"]


@pytest.mark.parametrize(
    ("role", "config_id", "words"),
    [
        ("retrieval", "mistral-chat", "does not support the retrieval role"),
        ("structuring", "off", "it is disabled"),
        ("structuring", "unverified", "has not been verified"),
        ("retrieval", "no-adapter", "no retrieval adapter exists"),
        ("structuring", "keyless", "the key setting OPENAI_API_KEY is not set"),
    ],
)
def test_a_refused_choice_saves_nothing_for_either_role(
    admin: TestClient, engine: Engine, role: str, config_id: str, words: str
) -> None:
    body = {"retrieval": "claude", "structuring": "claude", role: config_id}

    response = save(admin, body["retrieval"], body["structuring"])

    assert response.status_code == 422, response.text
    (error,) = response.json()["errors"]
    assert error["field"] == role
    assert config_id in error["message"] and words in error["message"]
    assert changes_of(engine) == []


def test_an_id_that_is_not_in_the_list_is_never_repeated(
    admin: TestClient, engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        response = save(admin, SENTINEL_KEY, SENTINEL_KEY + "\x00")

    assert response.status_code == 422
    assert [e["field"] for e in response.json()["errors"]] == ["retrieval", "structuring"]
    assert all("not in the approved list" in e["message"] for e in response.json()["errors"])
    assert "SENTINEL" not in response.text and "SENTINEL" not in caplog.text
    assert changes_of(engine) == []


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"retrieval": None}, "structuring"),
        ({"structuring": None}, "retrieval"),
        ({"retrieval": None, "structuring": 5}, "structuring"),
        ({"retrieval": [SENTINEL_KEY], "structuring": None}, "retrieval"),
        ({"retrieval": None, "structuring": None, "other": SENTINEL_KEY}, "other"),
    ],
)
def test_a_body_that_is_not_valid(admin: TestClient, body: dict[str, Any], field: str) -> None:
    response = admin.put(SETTINGS, json=body)

    assert response.status_code == 422, response.text
    assert [error["field"] for error in response.json()["errors"]] == [field]
    assert "SENTINEL" not in response.text
    assert_matches_contract(response, SETTINGS, "put")


def test_an_unchanged_value_is_not_checked_again(engine: Engine, settings: Settings) -> None:
    client = make_client(settings=settings, engine=engine, providers=build_providers(engine))
    sign_in(client, engine, role="admin")
    saved(client, "claude", None)
    disabled = settings_catalogue(
        configs(claude=config("claude", "anthropic", "messages", enabled=False))
    )
    later = make_client(
        settings=settings, engine=engine, providers=build_providers(engine, disabled)
    )
    sign_in(later, engine, role="admin")

    body = saved(later, "claude", "structurer")

    assert body["retrieval"]["config_id"] == "claude"
    assert body["retrieval"]["unusable"] == ["disabled"]
    assert changes_of(engine) == [
        ("retrieval", None, "claude"),
        ("structuring", None, "structurer"),
    ]


def test_a_removed_choice_stays_as_it_is(engine: Engine, settings: Settings) -> None:
    client = make_client(settings=settings, engine=engine, providers=build_providers(engine))
    sign_in(client, engine, role="admin")
    saved(client, "claude", "claude")
    without = settings_catalogue([item for item in configs() if item.id != "claude"])
    later = make_client(
        settings=settings, engine=engine, providers=build_providers(engine, without)
    )
    sign_in(later, engine, role="admin")

    body = read(later)

    assert body["structuring"]["effective_config_id"] == "claude"
    assert body["structuring"]["unusable"] == ["not_in_file"]


def test_two_simultaneous_saves_keep_the_chain_of_previous_ids(
    admin: TestClient, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved(admin, "searcher", "structurer")

    def slow(db: Any) -> Any:
        found = latest_settings(db)
        time.sleep(0.3)  # without the lock, both saves would now hold the same previous ids
        return found

    monkeypatch.setattr("app.providers.setting_routes.latest_settings", slow)
    answers: list[int] = []

    def put(config_id: str) -> None:
        body = {"retrieval": config_id, "structuring": config_id}
        answers.append(admin.put(SETTINGS, json=body).status_code)

    threads = [threading.Thread(target=put, args=(one,)) for one in ("claude", None)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert answers == [200, 200]
    for role in ("retrieval", "structuring"):
        chain = [(old, new) for of, old, new in changes_of(engine) if of == role]
        assert len(chain) == 3
        assert [old for old, _ in chain[1:]] == [new for _, new in chain[:-1]]


# --- access ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"), [("GET", CONFIGS), ("GET", SETTINGS), ("PUT", SETTINGS)]
)
def test_all_are_for_administrators(
    client: TestClient, engine: Engine, method: str, path: str
) -> None:
    body: dict[str, Any] = {}
    if method == "PUT":
        body = {"json": {"retrieval": "claude", "structuring": None}}

    assert_requires_administrator(client, engine, method, path, **body)

    member = create_session(engine, create_user(engine).id)
    for token in (None, member):
        response = send_with_session(client, method, path, token, **body)
        assert_matches_contract(response, path, method.lower())


def test_no_key_value_in_any_answer_log_or_telemetry_record(
    engine: Engine,
    settings: Settings,
    caplog: pytest.LogCaptureFixture,
    recording: Recording,
) -> None:
    environ = {name: SENTINEL_KEY for name in KEY_SETTINGS.values()}
    providers = build_providers(engine, environ=environ)
    client = make_client(settings=settings, engine=engine, providers=providers)
    sign_in(client, engine, role="admin")
    with caplog.at_level(logging.DEBUG):
        answers = [
            client.get(CONFIGS),
            client.get(SETTINGS),
            save(client, "claude", "claude"),
            save(client, "off", "unverified"),
            save(client, SENTINEL_KEY, None),
            client.put(SETTINGS, json={"retrieval": [SENTINEL_KEY]}),
            client.post(SEARCH, json={}),
            client.get("/admin/errors"),
            client.get("/health"),
        ]

    assert recording.spans()  # the requests are recorded
    for text in [*(answer.text for answer in answers), caplog.text, recording.everything()]:
        assert SENTINEL_KEY not in text and "SENTINEL" not in text


# --- the usage log --------------------------------------------------------------------------


def test_the_usage_log_holds_each_change(client: TestClient, engine: Engine) -> None:
    administrator = sign_in(client, engine, role="admin")
    saved(client, "claude", None)
    saved(client, "searcher", None)
    save(client, "off", None)  # refused: no record

    body = search(client, kind="provider_settings_changed")

    assert body["total"] == 2
    newest, first = body["events"]
    assert first == {
        "id": first["id"],
        "time": first["time"],
        "kind": "provider_settings_changed",
        "organisation_id": None,
        "organisation_name": None,
        "user_email": administrator.email,
        "run_id": None,
        "run_status": None,
        "run_counted": None,
        "run_cost_eur": None,
        "failure": None,
        "role": "retrieval",
        "previous_config_id": None,
        "new_config_id": "claude",
    }
    assert (newest["previous_config_id"], newest["new_config_id"]) == ("claude", "searcher")

    today = datetime.now(UTC).date().isoformat()
    by = {"kind": "provider_settings_changed"}
    assert search(client, **by, email=administrator.email[:6])["total"] == 2
    assert search(client, **by, email="nobody")["total"] == 0
    assert search(client, **by, **{"from": today})["total"] == 2
    assert search(client, **by, to="2000-01-01")["total"] == 0
    mine = str(administrator.organisation_id)
    assert search(client, organisation_id=mine)["total"] == 0


def test_pages_stay_exact_with_the_three_sources(
    client: TestClient, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(logs, "PAGE_SIZE", 3)
    sign_in(client, engine, role="admin")
    organisation_id = create_organisation(engine)
    for index in range(4):
        saved(client, ["claude", "searcher"][index % 2], None)
        create_run(engine, organisation_id, enqueue=False)
    everything = search(client, kind=None)

    seen: list[str] = []
    cursor = None
    while True:
        body = search(client, cursor=cursor)
        assert body["total"] == everything["total"] == 8
        seen += [row["id"] for row in body["events"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break

    assert len(seen) == len(set(seen)) == 8


# --- health and start-up --------------------------------------------------------------------


def test_health_lists_the_settings_of_the_choices_in_effect(
    engine: Engine, settings: Settings
) -> None:
    environ = {"GEMINI_API_KEY": SENTINEL_KEY, "PERPLEXITY_API_KEY": SENTINEL_KEY}
    providers = build_providers(engine, environ=environ)
    up = make_client(
        database_check=lambda: True, settings=settings, engine=engine, providers=providers
    )
    assert up.get("/health").json()["missing_settings"] == []
    # A key removed after the choice was saved.
    with_key = build_providers(engine, environ={**environ, "ANTHROPIC_API_KEY": "x"})
    saving = make_client(settings=settings, engine=engine, providers=with_key)
    sign_in(saving, engine, role="admin")
    saved(saving, "claude", None)

    assert up.get("/health").json()["missing_settings"] == ["ANTHROPIC_API_KEY"]

    down = make_client(
        database_check=lambda: False, settings=settings, engine=engine, providers=providers
    )
    answer = down.get("/health")
    assert answer.status_code == 503 and answer.json()["missing_settings"] == []


@pytest.mark.parametrize(
    "error", [OperationalError("SELECT", {}, Exception()), DatabaseUnavailable("gone")]
)
def test_health_answers_503_when_the_choice_cannot_be_read(
    engine: Engine, settings: Settings, error: Exception
) -> None:
    providers = build_providers(engine, environ={"PERPLEXITY_API_KEY": "x"})

    def failing() -> Any:
        raise error

    providers._choices = failing
    client = make_client(database_check=lambda: True, settings=settings, providers=providers)

    response = client.get("/health")

    assert response.status_code == 503
    assert response.json() == {
        "api": "available",
        "database": "unavailable",
        "missing_settings": ["GEMINI_API_KEY"],
    }
    # A failed read is never taken as "no choice".
    with pytest.raises(type(error)):
        providers.structuring()


def test_the_start_up_warning_lists_the_settings_of_the_choices(
    engine: Engine, database_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    providers = build_providers(engine, environ={"ANTHROPIC_API_KEY": "x"})
    first = make_client(engine=engine, providers=providers, database_url=database_url)
    sign_in(first, engine, role="admin")
    saved(first, "claude", None)
    settings = Settings(
        database_url=database_url,
        allowed_origins=(LOCAL_ORIGIN,),
        admin_email="admin@example.test",
        admin_password="first-start password",  # noqa: S106 - test credential
    )
    without = build_providers(engine, environ={})

    with (
        caplog.at_level(logging.WARNING, logger="app.main"),
        TestClient(
            create_app(replace(settings), engine=engine, providers=without), base_url=BASE_URL
        ),
    ):
        pass

    assert "Provider settings not set: ANTHROPIC_API_KEY, GEMINI_API_KEY" in caplog.text
