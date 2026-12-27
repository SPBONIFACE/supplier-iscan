"""The recorded fault of a run (#48): set when it pauses or fails, cleared when it resumes or ends
otherwise. Codes and configuration ids only."""

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.assessment.stage import structuring_client
from app.config import ConfigurationError, Settings
from app.deletion.service import Actor, delete_profile
from app.extraction.stage import _client
from app.models import Job, ProfileRun
from app.providers import StructuredOutputInvalid
from app.providers.errors import (
    ProviderCallError,
    ProviderConfigurationRefused,
    ProviderSettingMissing,
)
from app.redaction import RedactionUnavailable
from app.registries.http import RegistryUnavailable
from app.runs.executor import RUN_JOB
from app.runs.stages import DependencyUnavailable, StageContext
from app.worker import MAX_ATTEMPTS
from tests.auth_support import send_with_session
from tests.factories import create_session, create_user
from tests.runs_support import create_run, get_run, work

STAGES = ("identity", "collection", "extraction", "assessment")
SECRET = "Sentinelzqx text of an exception"
FIELDS = ("error_code", "error_provider", "error_config_id", "errored_at")


def raising(error: BaseException | None) -> dict[str, Any]:
    def stage(context: StageContext) -> None:
        if error is not None and context.stage == "collection":
            raise error

    return {name: stage for name in STAGES}


def fault(engine: Engine, run_id: uuid.UUID) -> tuple[Any, ...]:
    run = get_run(engine, run_id)
    return tuple(getattr(run, name) for name in FIELDS)


def assert_clear(engine: Engine, run_id: uuid.UUID) -> None:
    assert fault(engine, run_id) == (None, None, None, None)


def call_error(kind: Any) -> ProviderCallError:
    return ProviderCallError(provider="google", config_id="primary", kind=kind)


REFUSED = ProviderConfigurationRefused(provider=None, config_id="old-one", reason=SECRET)
NO_KEY = ProviderSettingMissing(provider="google", config_id="primary", setting="A_KEY")
BAD_OUTPUT = StructuredOutputInvalid(
    provider="google", config_id="primary", schema_name="x", attempts=2
)
KINDS = (
    "timeout",
    "connection",
    "authentication",
    "rate_limited",
    "rejected",
    "unavailable",
    "invalid_response",
    "unexpected",
)


@pytest.mark.parametrize(
    ("error", "status", "code", "provider", "config_id"),
    [
        *[(call_error(kind), "paused", f"provider_{kind}", "google", "primary") for kind in KINDS],
        (REFUSED, "paused", "configuration_not_approved", None, "old-one"),
        (NO_KEY, "paused", "setting_missing", "google", "primary"),
        (
            DependencyUnavailable("structuring_provider", call_error("timeout")),
            "paused",
            "provider_timeout",
            "google",
            "primary",
        ),
        (
            DependencyUnavailable("structuring_provider"),
            "paused",
            "provider_unavailable",
            None,
            None,
        ),
        (DependencyUnavailable("registry"), "paused", "registry_unavailable", None, None),
        (DependencyUnavailable("website"), "paused", "website_unavailable", None, None),
        (RedactionUnavailable(), "paused", "redaction_unavailable", None, None),
        (OperationalError(SECRET, {}, Exception()), "paused", "database_unavailable", None, None),
        (TimeoutError(SECRET), "paused", "network_failed", None, None),
        (RegistryUnavailable("gleif", SECRET), "failed", "registry_unavailable", None, None),
        (ConfigurationError(SECRET), "failed", "service_not_configured", None, None),
        (BAD_OUTPUT, "failed", "provider_invalid_response", "google", "primary"),
        (ValueError(SECRET), "failed", "unexpected", None, None),
    ],
)
def test_a_pause_or_failure_records_codes_and_ids_only(
    engine: Engine,
    settings: Settings,
    error: Exception,
    status: str,
    code: str,
    provider: str | None,
    config_id: str | None,
) -> None:
    organisation_id = create_user(engine).organisation_id
    run_id = create_run(engine, organisation_id)

    work(engine, settings, raising(error))

    run = get_run(engine, run_id)
    assert (run.status, run.error_code) == (status, code)
    assert (run.error_provider, run.error_config_id) == (provider, config_id)
    assert run.errored_at is not None
    assert SECRET not in str(fault(engine, run_id))


@pytest.mark.parametrize("factory", [structuring_client, _client])
def test_a_refused_structuring_provider_keeps_its_cause(factory: Any) -> None:
    class Refusing:
        def structuring(self) -> None:
            raise REFUSED

    with pytest.raises(DependencyUnavailable) as raised:
        factory(Refusing())

    assert raised.value.cause is REFUSED


def test_a_job_that_kills_its_worker_is_recorded_as_interrupted(
    engine: Engine, settings: Settings
) -> None:
    run_id = create_run(engine, create_user(engine).organisation_id)
    with Session(engine) as db:
        db.execute(update(Job).where(Job.kind == RUN_JOB).values(attempts=MAX_ATTEMPTS))
        db.commit()

    work(engine, settings, raising(None))

    assert fault(engine, run_id)[:3] == ("interrupted", None, None)


def paused_run(engine: Engine, settings: Settings) -> tuple[uuid.UUID, uuid.UUID, str]:
    user = create_user(engine)
    run_id = create_run(engine, user.organisation_id)
    work(engine, settings, raising(call_error("timeout")))
    assert fault(engine, run_id)[0] == "provider_timeout"
    return run_id, user.organisation_id, create_session(engine, user.id)


def test_resume_clears_and_a_second_pause_records_again(
    client: TestClient, engine: Engine, settings: Settings
) -> None:
    run_id, _, token = paused_run(engine, settings)
    first = fault(engine, run_id)[3]

    assert send_with_session(client, "POST", f"/runs/{run_id}/resume", token).status_code == 202
    assert_clear(engine, run_id)
    work(engine, settings, raising(call_error("rejected")))

    assert fault(engine, run_id)[0] == "provider_rejected"
    assert fault(engine, run_id)[3] > first
    assert send_with_session(client, "POST", f"/runs/{run_id}/resume", token).status_code == 202
    work(engine, settings, raising(None))
    assert get_run(engine, run_id).status == "completed"
    assert_clear(engine, run_id)


def test_stopping_a_paused_run_clears(
    client: TestClient, engine: Engine, settings: Settings
) -> None:
    run_id, _, token = paused_run(engine, settings)

    assert send_with_session(client, "POST", f"/runs/{run_id}/stop", token).status_code == 200

    assert_clear(engine, run_id)


def test_deleting_a_paused_run_clears_and_a_failed_one_keeps_its_code(
    engine: Engine, settings: Settings
) -> None:
    paused, organisation_id, _ = paused_run(engine, settings)
    failed = create_run(engine, organisation_id)
    work(engine, settings, raising(ValueError(SECRET)))

    for run_id in (paused, failed):
        with Session(engine) as db:
            delete_profile(db, run_id, Actor(organisation_id=organisation_id))

    assert_clear(engine, paused)
    assert fault(engine, failed)[0] == "unexpected"


def test_a_stop_asked_before_the_pause_records_nothing(engine: Engine, settings: Settings) -> None:
    run_id = create_run(engine, create_user(engine).organisation_id)

    def stage(context: StageContext) -> None:
        with Session(engine) as db:
            db.get_one(ProfileRun, run_id).stop_requested = True
            db.commit()
        raise call_error("timeout")

    work(engine, settings, {name: stage for name in STAGES})

    assert get_run(engine, run_id).status == "stopped"
    assert_clear(engine, run_id)


def test_a_run_resumed_by_the_previous_version_is_cleared_when_it_goes_on(
    engine: Engine, settings: Settings
) -> None:
    run_id = create_run(engine, create_user(engine).organisation_id)
    with Session(engine) as db:
        run = db.get_one(ProfileRun, run_id)
        run.error_code, run.error_config_id = "unexpected", "primary"
        db.commit()

    work(engine, settings, raising(None))

    assert_clear(engine, run_id)
