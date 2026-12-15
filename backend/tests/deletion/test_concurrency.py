"""Runs in progress and concurrent writes (#43, criterion 2): after a deletion nothing is written
for the profile, whoever writes (the worker, a review, a buyer-input write, a suppression job or
the end-of-run re-check)."""

import threading
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from app import queue
from app.assessment.stage import load_run
from app.config import Settings
from app.db import Database
from app.deletion.service import Actor, _delete_profile, delete_profile
from app.models import CrawlPermission, Fact, Job, ProfileRun, Source, SuppressionEntry
from app.models.runs import RUN_STAGES
from app.runs.stages import StageContext
from app.suppression import job as suppression_job
from app.suppression.job import SUPPRESSION_JOB, recheck_run
from app.worker import work_once
from tests.auth_support import send_with_session
from tests.deletion.completeness import assert_profile_deleted
from tests.deletion.support import Profile, full_profile
from tests.factories import create_organisation, create_session, create_user
from tests.runs_support import work

THIRD_PARTY = "trade-news.example"
WAIT = 1.0  # seconds a blocked request is given to show it waits


def _member(engine: Engine, organisation_id: uuid.UUID) -> str:
    return create_session(engine, create_user(engine, organisation_id=organisation_id).id)


def _run(engine: Engine, run_id: uuid.UUID) -> ProfileRun:
    with Session(engine) as db:
        run = db.get(ProfileRun, run_id)
        assert run is not None
        return run


def _jobs(engine: Engine) -> list[tuple[str, str]]:
    with Session(engine) as db:
        return [(job.kind, job.state) for job in db.scalars(select(Job).order_by(Job.created_at))]


def _recording_stages(calls: list[str]) -> dict[str, Any]:
    def stage(name: str) -> Any:
        def run(context: StageContext) -> None:
            calls.append(name)

        return run

    return {name: stage(name) for name in RUN_STAGES}


@pytest.mark.parametrize("status", ["queued", "paused"])
def test_a_queued_or_paused_run_is_stopped_and_its_job_does_nothing(
    client: TestClient, engine: Engine, settings: Settings, status: str
) -> None:
    organisation_id = create_organisation(engine)
    token = _member(engine, organisation_id)
    profile = full_profile(engine, organisation_id, status=status, enqueue=True)
    counted = status == "queued"  # a paused run does not count while it waits
    with Session(engine) as db:
        db.execute(
            update(ProfileRun)
            .where(ProfileRun.id == profile.run_id)
            .values(counts_against_quota=counted)
        )
        db.commit()

    assert send_with_session(client, "DELETE", f"/runs/{profile.run_id}", token).status_code == 204
    calls: list[str] = []
    assert work(engine, settings, _recording_stages(calls)) is True

    assert calls == []
    assert _jobs(engine) == [("profile_run", "done")]
    run = _run(engine, profile.run_id)
    assert (run.status, run.stop_requested) == ("stopped", True)
    assert run.counts_against_quota is counted  # unchanged by the deletion
    assert_profile_deleted(engine, [profile.run_id], [profile.identity_id], profile.needles)


def test_a_stage_that_resumes_after_the_deletion_writes_no_row(
    engine: Engine, settings: Settings
) -> None:
    organisation_id = create_organisation(engine)
    profile = full_profile(engine, organisation_id, status="queued", enqueue=True)
    calls: list[str] = []

    def collection(context: StageContext) -> None:
        calls.append("collection")
        # The member deletes the profile while the stage is working...
        with Session(engine) as db:
            delete_profile(db, context.run_id, Actor(context.organisation_id))
        # ...and the stage resumes and stores a source, as the real one does.
        with context.database.session() as db:
            db.add(
                Source(
                    organisation_id=context.organisation_id,
                    run_id=context.run_id,
                    url=f"https://www.{profile.domain}/news",
                    fetched_at=datetime(2026, 12, 2, tzinfo=UTC),
                    content_type="text/html",
                    redacted_text=f"{profile.legal_name} opens a plant.",
                )
            )
            db.commit()

    stages = _recording_stages(calls) | {"collection": collection}
    assert work(engine, settings, stages) is True

    assert calls == ["collection"]  # the later stages never ran
    assert _jobs(engine) == [("profile_run", "done")]
    assert _run(engine, profile.run_id).status == "stopped"
    assert_profile_deleted(engine, [profile.run_id], [profile.identity_id], profile.needles)


def test_the_database_refuses_a_row_for_a_deleted_run(engine: Engine) -> None:
    organisation_id = create_organisation(engine)
    profile = full_profile(engine, organisation_id)
    with Session(engine) as db:
        delete_profile(db, profile.run_id, Actor(organisation_id))

    with Session(engine) as db, pytest.raises(Exception, match="the profile run is deleted"):
        db.add(
            CrawlPermission(
                organisation_id=organisation_id,
                run_id=profile.run_id,
                domain=profile.domain,
                robots_result="found",
                decision="allowed",
                checked_at=datetime(2026, 12, 2, tzinfo=UTC),
            )
        )
        db.commit()


def _in_thread(target: Any) -> tuple[threading.Thread, dict[str, Any]]:
    result: dict[str, Any] = {}

    def run() -> None:
        result["value"] = target()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, result


def _during_deletion(
    engine: Engine, profile: Profile, organisation_id: uuid.UUID, request: Any
) -> Any:
    """Send `request` while a deletion of the profile holds its locks, then commit it."""
    with Session(engine) as db:
        _delete_profile(db, organisation_id, profile.run_id)  # in progress, not committed
        thread, result = _in_thread(request)
        thread.join(WAIT)
        assert thread.is_alive(), "the write did not wait for the deletion"
        db.commit()
    thread.join(10)
    assert not thread.is_alive()
    return result["value"]


def test_a_review_arriving_during_the_deletion_gets_404(client: TestClient, engine: Engine) -> None:
    organisation_id = create_organisation(engine)
    token = _member(engine, organisation_id)
    profile = full_profile(engine, organisation_id)

    response = _during_deletion(
        engine,
        profile,
        organisation_id,
        lambda: send_with_session(
            client,
            "PATCH",
            f"/facts/{profile.fact_id}",
            token,
            json={"status": "corrected", "value": "1951", "version": 1},
        ),
    )

    assert response.status_code == 404, response.text
    assert_profile_deleted(engine, [profile.run_id], [profile.identity_id], profile.needles)


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/buyer-inputs/notes", {"text": "Call them in May.", "version": 0}),
        ("/criteria", {"criteria": ["ISO 14001"], "version": 0}),
        ("/buyer-context", {"relationship": "new", "version": 0}),
    ],
)
def test_a_buyer_input_write_arriving_during_the_deletion_gets_404(
    client: TestClient, engine: Engine, path: str, body: dict[str, Any]
) -> None:
    organisation_id = create_organisation(engine)
    token = _member(engine, organisation_id)
    profile = full_profile(engine, organisation_id)

    response = _during_deletion(
        engine,
        profile,
        organisation_id,
        lambda: send_with_session(client, "PUT", f"/runs/{profile.run_id}{path}", token, json=body),
    )

    assert response.status_code == 404, response.text
    assert_profile_deleted(engine, [profile.run_id], [profile.identity_id], profile.needles)


def test_a_write_that_comes_first_is_removed_by_the_deletion_that_waits_for_it(
    client: TestClient, engine: Engine
) -> None:
    organisation_id = create_organisation(engine)
    token = _member(engine, organisation_id)
    profile = full_profile(engine, organisation_id)

    with Session(engine) as writer:
        writer.add(
            CrawlPermission(
                organisation_id=organisation_id,
                run_id=profile.run_id,
                domain=THIRD_PARTY,
                robots_result="not_checked",
                suppression_hit=True,
                decision="excluded",
                checked_at=datetime(2026, 12, 2, tzinfo=UTC),
            )
        )
        writer.flush()  # the trigger holds the run row (FOR SHARE) until the commit
        thread, result = _in_thread(
            lambda: send_with_session(client, "DELETE", f"/runs/{profile.run_id}", token)
        )
        thread.join(WAIT)
        assert thread.is_alive(), "the deletion did not wait for the write"
        writer.commit()
    thread.join(10)

    assert result["value"].status_code == 204
    assert_profile_deleted(engine, [profile.run_id], [profile.identity_id], profile.needles)


def _third_party_source(engine: Engine, profile: Profile, organisation_id: uuid.UUID) -> None:
    """A source on another site with its text, and a fact citing it with a value: the suppression
    job empties the one and clears the other (and so holds their row locks) before it records the
    exclusion (QA D1)."""
    url = f"https://{THIRD_PARTY}/article"
    with Session(engine) as db:
        source = Source(
            organisation_id=organisation_id,
            run_id=profile.run_id,
            url=url,
            fetched_at=datetime(2026, 12, 2, tzinfo=UTC),
            content_type="text/html",
            redacted_text="An article about the plant.",
        )
        db.add(source)
        db.flush()
        db.add(
            Fact(
                organisation_id=organisation_id,
                run_id=profile.run_id,
                section="company_overview",
                field="headcount",
                status="proposed",
                value="250",
                quote="An article about the plant.",
                source_id=source.id,
                source_url=url,
                source_type="third_party",
                publisher=THIRD_PARTY,
                fetched_at=datetime(2026, 12, 2, tzinfo=UTC),
            )
        )
        db.commit()


def _entry(engine: Engine, enqueue: bool) -> uuid.UUID:
    with Session(engine) as db:
        entry = SuppressionEntry(kind="domain", value=THIRD_PARTY, redaction_status="pending")
        db.add(entry)
        db.flush()
        if enqueue:
            queue.enqueue(db, SUPPRESSION_JOB, {"entry_id": str(entry.id)})
        db.commit()
        return entry.id


def _pause_before_the_exclusion(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any]:
    """The suppression code stops right before it records the exclusion, with its source and fact
    changes written (row locks held); it goes on when `go` is set."""
    ready, go = threading.Event(), threading.Event()
    original = suppression_job._record_exclusion

    def paused(db: Session, *args: Any) -> bool:
        db.flush()
        ready.set()
        go.wait(10)
        return original(db, *args)

    monkeypatch.setattr(suppression_job, "_record_exclusion", paused)
    return ready, go


def _delete_while_paused(
    client: TestClient, token: str, profile: Profile, ready: Any, go: Any, writer: Any
) -> Any:
    """The suppression code (`writer`) runs to the pause; a profile deletion arrives; then the
    suppression code goes on. Before QA D1 was fixed, PostgreSQL ended this in a deadlock."""
    writer_thread, writer_result = _in_thread(writer)
    assert ready.wait(10)
    deleter, deleted = _in_thread(
        lambda: send_with_session(client, "DELETE", f"/runs/{profile.run_id}", token)
    )
    deleter.join(WAIT)
    assert deleter.is_alive(), "the deletion did not wait for the suppression job"
    go.set()
    writer_thread.join(20)
    deleter.join(20)
    assert not writer_thread.is_alive() and not deleter.is_alive()
    response = deleted["value"]
    assert response.status_code == 204, response.text
    return writer_result.get("value")


def test_a_suppression_job_racing_the_deletion_completes_and_the_deletion_waits(
    client: TestClient, engine: Engine, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    organisation_id = create_organisation(engine)
    token = _member(engine, organisation_id)
    profile = full_profile(engine, organisation_id)
    _third_party_source(engine, profile, organisation_id)
    entry_id = _entry(engine, enqueue=True)
    ready, go = _pause_before_the_exclusion(monkeypatch)

    _delete_while_paused(client, token, profile, ready, go, lambda: work(engine, settings))

    # The job finished in its first attempt (no deadlock victim, no retry), and the deletion that
    # waited for it removed what it wrote.
    with Session(engine) as db:
        jobs = [(job.kind, job.state, job.attempts) for job in db.scalars(select(Job))]
        entry = db.get(SuppressionEntry, entry_id)
        assert entry is not None
        assert (entry.redaction_status, entry.redaction_profiles_affected) == ("completed", 1)
    assert jobs == [(SUPPRESSION_JOB, "done", 1)]
    assert_profile_deleted(engine, [profile.run_id], [profile.identity_id], profile.needles)


def test_the_end_of_run_recheck_racing_the_deletion_completes_and_the_deletion_waits(
    client: TestClient,
    engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO")
    organisation_id = create_organisation(engine)
    token = _member(engine, organisation_id)
    profile = full_profile(engine, organisation_id)
    _third_party_source(engine, profile, organisation_id)
    _entry(engine, enqueue=False)
    ready, go = _pause_before_the_exclusion(monkeypatch)

    _delete_while_paused(
        client,
        token,
        profile,
        ready,
        go,
        lambda: recheck_run(Database(None, engine), profile.run_id),
    )

    assert "suppression re-check failed" not in caplog.text
    assert "suppression re-check changed the run" in caplog.text
    assert_profile_deleted(engine, [profile.run_id], [profile.identity_id], profile.needles)


def test_a_suppression_job_after_the_deletion_finds_nothing(
    engine: Engine, settings: Settings
) -> None:
    organisation_id = create_organisation(engine)
    profile = full_profile(engine, organisation_id)
    _third_party_source(engine, profile, organisation_id)
    entry_id = _entry(engine, enqueue=True)
    with Session(engine) as db:
        delete_profile(db, profile.run_id, Actor(organisation_id))

    assert work(engine, settings) is True

    with Session(engine) as db:
        entry = db.get(SuppressionEntry, entry_id)
        assert entry is not None
        assert (entry.redaction_status, entry.redaction_profiles_affected) == ("completed", 0)
    assert_profile_deleted(engine, [profile.run_id], [profile.identity_id], profile.needles)


def test_the_recheck_of_a_deleted_run_changes_nothing(engine: Engine) -> None:
    organisation_id = create_organisation(engine)
    profile = full_profile(engine, organisation_id)
    _entry(engine, enqueue=False)
    with Session(engine) as db:
        delete_profile(db, profile.run_id, Actor(organisation_id))

    recheck_run(Database(None, engine), profile.run_id)

    assert_profile_deleted(engine, [profile.run_id], [profile.identity_id], profile.needles)


def test_a_queued_drafting_job_of_a_deleted_profile_does_nothing(
    client: TestClient, engine: Engine, settings: Settings
) -> None:
    organisation_id = create_organisation(engine)
    token = _member(engine, organisation_id)
    profile = full_profile(engine, organisation_id)
    with Session(engine) as db:
        db.execute(
            update(ProfileRun)
            .where(ProfileRun.id == profile.run_id)
            .values(assessment_drafted_at=datetime(2026, 12, 1, tzinfo=UTC))
        )
        db.commit()
    fit = send_with_session(client, "POST", f"/runs/{profile.run_id}/fit", token)
    assert fit.status_code == 202, fit.text
    loaded: list[Any] = []

    def drafter(database: Database, providers: Any, run_id: uuid.UUID, *_: Any) -> None:
        # What `run_draft_job` reads first: nothing for a deleted profile, so it returns
        # before any provider call or any row.
        loaded.append(load_run(database, run_id, set()))

    assert send_with_session(client, "DELETE", f"/runs/{profile.run_id}", token).status_code == 204
    assert work_once(Database(None, engine), settings, "worker-1", drafter=drafter) is True

    assert loaded == [None]
    assert _jobs(engine) == [("assessment_part", "done")]
    assert_profile_deleted(engine, [profile.run_id], [profile.identity_id], profile.needles)
