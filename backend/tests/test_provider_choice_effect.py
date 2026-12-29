"""Which configuration each run calls (#48, part 3): recorded when the run starts, read by a
worker built separately on the same database, never replaced by another."""

import uuid
from collections.abc import Callable, Mapping
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event, select, update
from sqlalchemy.orm import Session

from app import queue
from app.assessment.drafting import ASSESSMENT_JOB, run_draft_job
from app.assessment.stage import structuring_client
from app.collection.settings import CollectionSettings
from app.collection.stage import make_collection_stage
from app.config import Settings
from app.crawl import build_client
from app.db import Database, utc_now
from app.models import Job, ProfileRun, ProviderSetting, SupplierIdentity
from app.providers import Providers, RetrievalRequest, StructuringRequest
from app.providers.fake import FakeRetrievalAdapter, FakeStructuringAdapter
from app.runs.executor import RunEnvironment, execute_run
from app.runs.stages import DependencyUnavailable, LeaseLost, Stage, StageContext, no_op
from app.worker import work_once
from tests.admin_support import sign_in
from tests.assessment.test_stage import answer, items_of, priority, setup
from tests.auth_support import send_with_session
from tests.collection.support import CONTACT, HOST, RESOLVER, html
from tests.extraction import test_gap_search as gap
from tests.extraction.support import DEFINITION, PROMPTS, scripted
from tests.factories import create_organisation, create_session, create_user
from tests.http_client.support import MockSite
from tests.provider_settings_support import (
    ENVIRON,
    build_providers,
    calls_of,
    configs,
    settings_catalogue,
)
from tests.providers.support import Company, config
from tests.redacted import redacted
from tests.runs_support import create_identity, create_run, get_run
from tests.support import make_client

COMPANY = '{"legal_name": "Acme", "country": "FR"}'
DEFAULTS = [("retrieval", "searcher"), ("structuring", "structurer")]
CHOSEN = [("retrieval", "claude"), ("structuring", "claude")]


def fakes() -> dict[str, Any]:
    return {
        "structuring": FakeStructuringAdapter([COMPANY] * 30),
        "retrieval": FakeRetrievalAdapter([[] for _ in range(30)]),
    }


def retrieve(context: StageContext) -> None:
    assert context.providers is not None
    request = RetrievalRequest("i", redacted("q"), max_results=3)
    context.providers.retrieval().retrieve(request, context.call_context)


def structure(context: StageContext) -> None:
    client = structuring_client(context.providers)
    client.structure(StructuringRequest("i", redacted("d")), Company, context.call_context)


STAGES: Mapping[str, Stage] = {
    "identity": no_op,
    "collection": retrieve,
    "extraction": structure,
    "assessment": no_op,
}


class App:
    """The API, with a member and an administrator, and a worker that shares only the database."""

    def __init__(self, engine: Engine, settings: Settings) -> None:
        self.engine, self.settings = engine, settings
        self.client: TestClient = make_client(
            settings=settings, engine=engine, providers=build_providers(engine)
        )
        self.worker = build_providers(engine, **fakes())
        self.organisation_id = create_organisation(engine)
        member = create_user(engine, organisation_id=self.organisation_id)
        self.member = create_session(engine, member.id)

    def choose(self, retrieval: str | None, structuring: str | None) -> None:
        sign_in(self.client, self.engine, role="admin")
        body = {"retrieval": retrieval, "structuring": structuring}
        response = self.client.put("/admin/provider-settings", json=body)
        assert response.status_code == 200, response.text

    def start(self) -> uuid.UUID:
        identity = create_identity(self.engine, self.organisation_id)
        response = send_with_session(
            self.client, "POST", "/runs", self.member, json={"identity_id": str(identity)}
        )
        assert response.status_code == 202, response.text
        return uuid.UUID(response.json()["id"])

    def resume(self, run_id: uuid.UUID) -> None:
        response = send_with_session(self.client, "POST", f"/runs/{run_id}/resume", self.member)
        assert response.status_code == 202, response.text

    def work(
        self,
        stages: Mapping[str, Stage] = STAGES,
        providers: Providers | None = None,
        later: timedelta = timedelta(0),
    ) -> None:
        assert work_once(
            Database(None, self.engine),
            self.settings,
            "worker",
            stages,
            providers=providers or self.worker,
            now=lambda: utc_now() + later,
        )


@pytest.fixture
def app(engine: Engine, settings: Settings) -> App:
    return App(engine, settings)


def test_a_choice_applies_to_runs_started_after_it_without_a_restart(app: App) -> None:
    before = app.start()  # queued before the change
    assert app.worker.selected("structuring") == "structurer"
    app.choose("claude", "claude")
    # The effective choice at the time of each call, as the identity chat makes it.
    assert app.worker.structuring().config_id == "claude"

    app.work()
    assert calls_of(app.engine) == DEFAULTS
    after = app.start()
    app.work()

    assert calls_of(app.engine)[2:] == CHOSEN
    old, new = get_run(app.engine, before), get_run(app.engine, after)
    assert (old.structuring_config_id, old.retrieval_config_chosen) == ("structurer", False)
    assert (new.retrieval_config_id, new.structuring_config_id) == ("claude", "claude")
    assert new.retrieval_config_chosen is True


def test_both_roles_are_read_in_one_statement_at_run_start(app: App) -> None:
    app.choose("claude", "claude")
    read: list[str] = []

    def record(*args: Any) -> None:
        if "FROM provider_settings" in args[2]:
            read.append(args[2])

    event.listen(app.engine, "before_cursor_execute", record)
    try:
        app.start()
    finally:
        event.remove(app.engine, "before_cursor_execute", record)

    assert len(read) == 1


def test_a_paused_and_resumed_run_keeps_its_configurations(app: App) -> None:
    run_id = app.start()

    def down(context: StageContext) -> None:
        raise DependencyUnavailable("structuring_provider")

    app.work({**STAGES, "extraction": down})
    app.choose("claude", "claude")
    app.resume(run_id)
    app.work()

    assert get_run(app.engine, run_id).status == "completed"
    assert calls_of(app.engine) == DEFAULTS


def test_a_run_claimed_again_after_a_lost_lease_keeps_its_configurations(app: App) -> None:
    run_id = app.start()

    def lost(context: StageContext) -> None:
        raise LeaseLost

    app.work({**STAGES, "extraction": lost})
    app.choose("claude", "claude")
    app.work(later=app.settings.run_lease * 2)

    assert get_run(app.engine, run_id).status == "completed"
    assert calls_of(app.engine) == DEFAULTS


def test_a_run_without_a_record_uses_the_default_never_the_choice(app: App) -> None:
    app.choose("claude", "claude")
    create_run(app.engine, app.organisation_id)  # as an older or a rolled-back API writes it

    app.work()

    assert calls_of(app.engine) == DEFAULTS


def record_run(engine: Engine, run_id: uuid.UUID, **values: Any) -> None:
    with Session(engine) as db:
        db.execute(update(ProfileRun).where(ProfileRun.id == run_id).values(**values))
        db.commit()


def drafted_run(app: "App", status: str = "completed") -> tuple[uuid.UUID, dict[str, Any]]:
    """A drafted run that recorded `claude` for structuring, with a criterion for the fit part."""
    engine = app.engine
    organisation_id, run_id, facts = setup(engine)
    member = create_user(engine, organisation_id=organisation_id)
    body = {"criteria": ["Certified quality system"], "version": 0}
    response = send_with_session(
        app.client, "PUT", f"/runs/{run_id}/criteria", create_session(engine, member.id), json=body
    )
    assert response.status_code == 200, response.text
    record_run(
        engine,
        run_id,
        status=status,
        assessment_drafted_at=utc_now(),
        retrieval_config_id="searcher",
        structuring_config_id="claude",
        retrieval_config_chosen=False,
    )
    return run_id, facts


def reply(part: str, facts: dict[str, Any]) -> str:
    fact = str(facts["quality_management"])
    if part == "recommendations":
        return answer(priority(facts["quality_management"]))
    return answer({"kind": "fit", "text": "Certified, as required.", "cited_fact_ids": [fact]})


def draft(engine: Engine, run_id: uuid.UUID, part: str, providers: Providers) -> None:
    database = Database(None, engine)
    run_draft_job(database, providers, DEFINITION, PROMPTS, run_id, part, lambda: None)


def recorded(engine: Engine, run_id: uuid.UUID) -> tuple[Any, ...]:
    run = get_run(engine, run_id)
    return (run.retrieval_config_id, run.structuring_config_id, run.retrieval_config_chosen)


def provenance(engine: Engine, run_id: uuid.UUID) -> set[tuple[str, str]]:
    return {(item.provider, item.model_id) for item in items_of(engine, run_id)}


def choose_structuring(engine: Engine, config_id: str) -> None:
    """A saved choice, written as a save would (the API refuses an unusable one)."""
    with Session(engine) as db:
        db.add(
            ProviderSetting(
                role="structuring",
                provider_config_id=config_id,
                previous_config_id=None,
                updated_by=create_user(engine, role="admin").id,
            )
        )
        db.commit()


GONE: dict[str, dict[str, Any]] = {
    "disabled": {"claude": config("claude", "anthropic", "messages", enabled=False)},
    "removed": {"claude": config("other", "anthropic", "messages")},
}


@pytest.mark.parametrize("part", ["fit", "recommendations"])
@pytest.mark.parametrize("gone", GONE)
@pytest.mark.parametrize(
    ("saved", "used", "stored"),
    [
        # another provider than the default, so that the stored provenance tells them apart
        ("mistral-chat", "mistral-chat", ("mistral", "model-1")),
        (None, "structurer", ("google", "model-1")),
    ],
    ids=["saved choice", "default"],
)
def test_drafting_on_a_finished_run_uses_the_choice_in_effect(
    app: App,
    engine: Engine,
    part: str,
    gone: str,
    saved: str | None,
    used: str,
    stored: tuple[str, str],
) -> None:
    run_id, facts = drafted_run(app)
    cat = settings_catalogue(configs(**GONE[gone]))
    adapter = FakeStructuringAdapter([reply(part, facts)])
    providers = build_providers(engine, cat, structuring=adapter)
    if saved:
        choose_structuring(engine, saved)  # after the reader was built: read when the job starts
    before = recorded(engine, run_id)

    draft(engine, run_id, part, providers)

    assert calls_of(engine) == [("structuring", used)]
    assert provenance(engine, run_id) == {stored}
    assert recorded(engine, run_id) == before


@pytest.mark.parametrize("part", ["fit", "recommendations"])
@pytest.mark.parametrize("choice", ["off", "unverified", "keyless", "no-adapter", "not-listed"])
def test_an_unusable_choice_drafts_nothing_on_a_finished_run(
    app: App, engine: Engine, part: str, choice: str
) -> None:
    run_id, facts = drafted_run(app)
    adapter = FakeStructuringAdapter([reply(part, facts)] * 2)
    environ = {k: v for k, v in ENVIRON.items() if k != "OPENAI_API_KEY"}
    providers = build_providers(engine, environ=environ, structuring=adapter)
    draft(engine, run_id, part, providers)
    kept = [(item.id, item.text) for item in items_of(engine, run_id)]
    assert kept
    choose_structuring(engine, choice)
    before = recorded(engine, run_id)

    with pytest.raises(DependencyUnavailable):
        draft(engine, run_id, part, providers)

    assert len(adapter.calls) == 1 and len(calls_of(engine)) == 1  # neither claude nor the default
    assert [(item.id, item.text) for item in items_of(engine, run_id)] == kept
    assert recorded(engine, run_id) == before


@pytest.mark.parametrize("part", ["fit", "recommendations"])
def test_a_queued_draft_uses_the_choice_in_effect_when_the_worker_runs_it(
    engine: Engine, app: App, part: str
) -> None:
    run_id, facts = drafted_run(app)
    with Session(engine) as db:
        queue.enqueue(db, ASSESSMENT_JOB, {"run_id": str(run_id), "part": part})
        db.commit()
    app.choose(None, "claude")
    app.choose(None, "mistral-chat")  # saved after the job was queued
    cat = settings_catalogue(configs(**GONE["disabled"]))
    worker = build_providers(engine, cat, structuring=FakeStructuringAdapter([reply(part, facts)]))

    def drafter(database: Database, providers: Any, run: uuid.UUID, name: str, beat: Any) -> None:
        run_draft_job(database, providers, DEFINITION, PROMPTS, run, name, beat)

    assert work_once(
        Database(None, engine), app.settings, "worker", providers=worker, drafter=drafter
    )

    assert calls_of(engine) == [("structuring", "mistral-chat")]
    assert items_of(engine, run_id)
    with Session(engine) as db:
        assert db.scalars(select(Job.state).where(Job.kind == ASSESSMENT_JOB)).all() == ["done"]
    assert recorded(engine, run_id) == ("searcher", "claude", False)


@pytest.mark.parametrize("status", ["queued", "running", "paused"])
def test_drafting_on_an_unfinished_run_keeps_the_recorded_configuration(
    app: App, engine: Engine, status: str
) -> None:
    run_id, facts = drafted_run(app, status)
    choose_structuring(engine, "mistral-chat")
    adapter = FakeStructuringAdapter([reply("recommendations", facts)])

    draft(engine, run_id, "recommendations", build_providers(engine, structuring=adapter))

    assert calls_of(engine) == [("structuring", "claude")]


@pytest.mark.parametrize(
    ("changed", "code"),
    [
        ({"claude": config("claude", "anthropic", "messages", enabled=False)}, "not_approved"),
        ({"claude": config("claude", "anthropic", "messages", verified=False)}, "not_approved"),
        ({"claude": config("other", "anthropic", "messages")}, "not_approved"),
        ({}, "setting_missing"),
    ],
    ids=["disabled", "unverified", "removed", "no key"],
)
def test_an_unusable_configuration_pauses_the_run_and_no_other_is_called(
    app: App, changed: dict[str, Any], code: str
) -> None:
    app.choose(None, "claude")
    run_id = app.start()
    environ = dict(ENVIRON)
    if code == "setting_missing":
        del environ["ANTHROPIC_API_KEY"]
    broken = build_providers(app.engine, settings_catalogue(configs(**changed)), environ, **fakes())

    app.work(providers=broken)  # disabled between collection and extraction

    run = get_run(app.engine, run_id)
    expected = "configuration_not_approved" if code == "not_approved" else code
    assert (run.status, run.stage, run.error_code) == ("paused", "extraction", expected)
    assert run.counts_against_quota is False
    assert calls_of(app.engine) == [("retrieval", "searcher")]
    sign_in(app.client, app.engine, role="admin")
    (listed,) = app.client.get("/admin/errors").json()["errors"]
    assert (listed["run_id"], listed["code"]) == (str(run_id), expected)

    app.resume(run_id)  # enabled again
    app.work()

    assert get_run(app.engine, run_id).status == "completed"
    assert calls_of(app.engine)[1:] == [("structuring", "claude")]


@pytest.mark.parametrize("chosen", [True, False])
def test_a_chosen_retrieval_configuration_is_checked_before_any_request(
    engine: Engine, chosen: bool
) -> None:
    organisation_id = create_organisation(engine)
    run_id = create_run(engine, organisation_id)
    lei = {"lei": "529900T8BM49AURSDO55"} if chosen else {}
    with Session(engine) as db:
        db.execute(update(SupplierIdentity).values(website=f"https://{HOST}", registry_ids=lei))
        db.commit()
    record_run(engine, run_id, retrieval_config_id="off", retrieval_config_chosen=chosen)
    site = MockSite({(HOST, "/"): html("<p>Acme Supplies SA</p>")})
    registers: list[object] = []
    stage = make_collection_stage(
        CONTACT,
        CollectionSettings(min_delay_seconds=0, backoff_seconds=0),
        client_factory=lambda **kw: build_client(
            CONTACT, resolver=RESOLVER, inner_transport=site.transport, **kw
        ),
        register_fetch=recording(registers),
    )
    stages = {"identity": no_op, "collection": stage, "extraction": no_op, "assessment": no_op}
    env = RunEnvironment(
        Database(None, engine), stages, build_providers(engine, **fakes()), lambda: None
    )

    execute_run(env, run_id)

    run = get_run(engine, run_id)
    if chosen:
        assert (run.status, run.error_code) == ("paused", "configuration_not_approved")
        assert run.error_config_id == "off" and run.counts_against_quota is False
        assert site.seen == [] and registers == []
    else:  # an unusable default: the run goes on without retrieval, as before
        assert run.status == "completed" and site.seen
    assert calls_of(engine) == []


def recording(seen: list[object]) -> Callable[..., Any]:
    def fetch(*args: Any, **kwargs: Any) -> Any:
        seen.append(args)
        raise AssertionError("no register request is expected")

    return fetch


def test_the_targeted_search_never_fails_the_run_for_an_unusable_choice(engine: Engine) -> None:
    organisation_id, run_id = gap.start(engine)
    structuring = scripted(gap.answer_plants)
    providers = gap.providers(structuring, FakeRetrievalAdapter([])).pinned(
        {"retrieval": "gone"}, retrieval_chosen=True
    )
    site = MockSite({})

    assert gap.run_stage(engine, organisation_id, run_id, providers, site) is None

    assert site.seen == []
