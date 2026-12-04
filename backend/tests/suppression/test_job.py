"""#46 Part A: applying suppression entries to existing profiles (background job), the end-of-run
re-check, and the regressions of later runs (#17 crawl path, #19 redaction gate).

Invented names and domains only.
"""

import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.crawl import DatabaseSuppressionList, excluded_sources
from app.crawl.permissions import EXCLUSION_MESSAGE, check_domain
from app.db import Database
from app.demo import pdf_cache
from app.extraction.grounding import normalise, quote_in_text
from app.models import (
    AssessmentItem,
    CrawlPermission,
    DemoProfile,
    Fact,
    IdentitySession,
    Job,
    ProfileRun,
    Source,
    SuppressionEntry,
)
from app.models.runs import RUN_STAGES
from app.redaction.engine import apply_omissions, forced_name_spans
from app.redaction.gate import RedactionGate, database_suppressed_names
from app.redaction.text import OMISSION
from app.runs.stages import StageContext, no_op
from app.suppression import job as suppression_job
from app.suppression.job import MAX_ATTEMPTS, SUPPRESSION_JOB
from tests.admin_support import sign_in
from tests.demo.support import AUTHOR as DEMO_AUTHOR
from tests.demo.support import build, finished_run
from tests.extraction.support import add_source
from tests.factories import create_organisation
from tests.runs_support import create_run, work
from tests.support import make_client

PATH = "/admin/suppression-entries"
NAME = "Orla Quennevic"
DOMAIN = "forum-usinage.example"
NAME_TEXT = f"Our quality manager {NAME} signed the ISO 9001 audit report in 2025."
NAME_QUOTE = f"{NAME} signed the ISO 9001 audit report"


def add(client: TestClient, kind: str, value: str) -> str:
    response = client.post(PATH, json={"kind": kind, "value": value, "reason": "Ref. T-100"})
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


def status_of(client: TestClient, entry_id: str) -> dict[str, Any]:
    response = client.get(f"{PATH}/{entry_id}/status")
    assert response.status_code == 200, response.text
    return dict(response.json())


def drain(engine: Engine, settings: Settings) -> None:
    while work(engine, settings):
        pass


def add_fact(
    engine: Engine,
    organisation_id: uuid.UUID,
    run_id: uuid.UUID,
    source_id: uuid.UUID | None,
    url: str,
    quote: str,
    value: str,
    field: str = "certifications",
) -> uuid.UUID:
    with Session(engine) as db:
        fact = Fact(
            organisation_id=organisation_id,
            run_id=run_id,
            section="quality",
            field=field,
            status="proposed",
            value=value,
            quote=quote,
            source_id=source_id,
            source_url=url,
            source_type="third_party",
        )
        db.add(fact)
        db.commit()
        return fact.id


def add_statement(
    engine: Engine, organisation_id: uuid.UUID, run_id: uuid.UUID, fact_id: uuid.UUID, text: str
) -> uuid.UUID:
    with Session(engine) as db:
        item = AssessmentItem(
            organisation_id=organisation_id,
            run_id=run_id,
            position=1,
            kind="strength",
            text=text,
            cited_fact_ids=[str(fact_id)],
            provider="fake",
            model_id="m",
            model_version="1",
            prompt_id="p",
            prompt_version="1",
            generated_at=datetime(2026, 11, 27, tzinfo=UTC),
        )
        db.add(item)
        db.commit()
        return item.id


class Profile:
    """One finished run of an organisation, with a source on the suppressed domain (and a
    subdomain), a source naming the person, facts citing both, and a statement."""

    def __init__(self, engine: Engine) -> None:
        self.organisation_id = create_organisation(engine)
        self.run_id = create_run(engine, self.organisation_id, status="completed", enqueue=False)
        self.forum = add_source(
            engine,
            self.organisation_id,
            self.run_id,
            f"https://shop.{DOMAIN}/thread/12",
            "Forum post: the plant runs three shifts.",
        )
        self.named = add_source(
            engine, self.organisation_id, self.run_id, "https://news.example/a", NAME_TEXT
        )
        self.forum_fact = add_fact(
            engine,
            self.organisation_id,
            self.run_id,
            self.forum,
            f"https://shop.{DOMAIN}/thread/12",
            "the plant runs three shifts",
            "Three shifts",
            field="shifts",
        )
        self.named_fact = add_fact(
            engine,
            self.organisation_id,
            self.run_id,
            self.named,
            "https://news.example/a",
            NAME_QUOTE,
            f"ISO 9001 (audit signed by {NAME})",
        )
        self.statement = add_statement(
            engine,
            self.organisation_id,
            self.run_id,
            self.forum_fact,
            f"Strength: three shifts; contact {NAME.upper()}.",
        )


def get(engine: Engine, model: Any, row_id: uuid.UUID) -> Any:
    with Session(engine) as db:
        return db.get(model, row_id)


# The request path


def test_adding_queues_the_job_and_answers_before_it_runs(
    client: TestClient, engine: Engine
) -> None:
    sign_in(client, engine, role="admin")
    profile = Profile(engine)

    entry_id = add(client, "person_name", NAME)

    assert status_of(client, entry_id) == {"status": "pending", "profiles_affected": None}
    with Session(engine) as db:
        (job,) = db.scalars(select(Job).where(Job.kind == SUPPRESSION_JOB)).all()
    assert job.state == "queued" and job.payload["entry_id"] == entry_id
    assert "Quennevic" not in str(job.payload)  # only the id travels
    # Nothing changed yet: the request did not touch any profile.
    assert get(engine, Source, profile.named).redacted_text == NAME_TEXT


def test_status_is_for_administrators_and_404_for_an_unknown_entry(
    client: TestClient, engine: Engine
) -> None:
    from tests.admin_support import assert_requires_administrator

    assert_requires_administrator(client, engine, "GET", f"{PATH}/{uuid.uuid4()}/status")
    sign_in(client, engine, role="admin")
    assert client.get(f"{PATH}/{uuid.uuid4()}/status").status_code == 404
    assert client.get(f"{PATH}/not-a-uuid/status").status_code == 404


# Person-name entries


def test_a_name_entry_is_redacted_in_every_stored_place_and_the_quote_stays_grounded(
    client: TestClient, engine: Engine, settings: Settings
) -> None:
    sign_in(client, engine, role="admin")
    profile = Profile(engine)
    other = Profile(engine)  # another organisation: the job covers every organisation
    with Session(engine) as db:
        session = IdentitySession(
            organisation_id=profile.organisation_id,
            name="Acme Supplies SA",
            profile_language="en",
            ui_language="en",
            transcript=[
                {"id": "1", "role": "user", "kind": "text", "text": f"Ask maelle about {NAME}"},
                {"id": "2", "role": "assistant", "kind": "text", "text": "No name here."},
            ],
        )
        db.add(session)
        db.commit()
        session_id = session.id

    entry_id = add(client, "person_name", "  orla   QUENNEVIC ")
    drain(engine, settings)

    source = get(engine, Source, profile.named)
    fact = get(engine, Fact, profile.named_fact)
    statement = get(engine, AssessmentItem, profile.statement)
    assert NAME not in source.redacted_text and OMISSION in source.redacted_text
    assert fact.value == f"ISO 9001 (audit signed by {OMISSION})"
    assert fact.quote == f"{OMISSION} signed the ISO 9001 audit report"
    assert fact.quote_redacted is True
    assert quote_in_text(fact.quote, normalise(source.redacted_text))  # grounding check
    assert statement.text == f"Strength: three shifts; contact {OMISSION}."
    transcript = get(engine, IdentitySession, session_id).transcript
    assert transcript[0]["text"] == f"Ask maelle about {OMISSION}"
    assert transcript[1]["text"] == "No name here."
    assert NAME not in get(engine, Source, other.named).redacted_text
    assert status_of(client, entry_id) == {"status": "completed", "profiles_affected": 2}


def test_a_quote_cut_inside_the_name_is_widened_and_stays_grounded() -> None:
    names = suppression_job._Names([NAME])
    old_text = f"Signed by {NAME} on site."
    new_text = apply_omissions(old_text, forced_name_spans(old_text, (NAME,)))

    quote = names.redact_quote("Signed by Orla Quenn", old_text, new_text)

    assert quote == f"Signed by {OMISSION}"
    assert quote_in_text(quote, normalise(new_text))


def test_matching_is_whole_word_and_finds_a_han_name_standing_apart() -> None:
    assert forced_name_spans("Martinez and Martini met.", ("Martin",)) == []
    assert forced_name_spans("Dr Martin met.", ("martin",)) == [(3, 9)]
    assert forced_name_spans("Signed: MÜLLER and Mueller.", ("Müller",)) == [(8, 14), (19, 26)]
    assert forced_name_spans("联系人：李明华 先生", ("李明华",)) == [(4, 7)]
    # Documented limit, as in the #19 gate: a Han character is a word character, so a Han name
    # written inside running Han text with no separator is not matched as a whole word.
    assert forced_name_spans("联系人李明华先生", ("李明华",)) == []


def test_running_the_job_twice_changes_nothing_more(
    client: TestClient, engine: Engine, settings: Settings
) -> None:
    sign_in(client, engine, role="admin")
    profile = Profile(engine)
    entry_id = add(client, "person_name", NAME)
    drain(engine, settings)
    domain_id = add(client, "domain", DOMAIN)
    drain(engine, settings)
    with Session(engine) as db:
        before = (
            db.get(Source, profile.named).redacted_text,  # type: ignore[union-attr]
            db.get(Fact, profile.named_fact).quote,  # type: ignore[union-attr]
            db.get(Fact, profile.forum_fact).value,  # type: ignore[union-attr]
            len(db.scalars(select(CrawlPermission)).all()),
        )

    with Session(engine) as db:
        entries = list(db.scalars(select(SuppressionEntry)))
        again = suppression_job.apply_entries(db, entries)
        db.commit()

    assert again.profiles == 0
    with Session(engine) as db:
        after = (
            db.get(Source, profile.named).redacted_text,  # type: ignore[union-attr]
            db.get(Fact, profile.named_fact).quote,  # type: ignore[union-attr]
            db.get(Fact, profile.forum_fact).value,  # type: ignore[union-attr]
            len(db.scalars(select(CrawlPermission)).all()),
        )
    assert after == before
    assert status_of(client, entry_id)["status"] == "completed"
    assert status_of(client, domain_id)["profiles_affected"] == 1


def test_a_second_run_of_the_same_job_keeps_the_count(
    client: TestClient, engine: Engine, settings: Settings
) -> None:
    """A job that outlives its lease is claimed by another worker: that run changes nothing and
    must not reset the recorded count to 0."""
    sign_in(client, engine, role="admin")
    Profile(engine)
    entry_id = add(client, "person_name", NAME)
    drain(engine, settings)
    assert status_of(client, entry_id)["profiles_affected"] == 1

    again = suppression_job.apply_entry(Database(None, engine), uuid.UUID(entry_id), lambda: None)

    assert again == 1
    assert status_of(client, entry_id) == {"status": "completed", "profiles_affected": 1}


# Domain entries


def test_a_domain_entry_deletes_source_text_and_empties_the_facts_citing_it(
    client: TestClient, engine: Engine, settings: Settings
) -> None:
    sign_in(client, engine, role="admin")
    profile = Profile(engine)

    entry_id = add(client, "domain", f"https://www.{DOMAIN}/")
    drain(engine, settings)

    assert get(engine, Source, profile.forum).redacted_text == ""
    assert get(engine, Source, profile.named).redacted_text == NAME_TEXT  # another domain
    fact = get(engine, Fact, profile.forum_fact)
    assert (fact.value, fact.quote, fact.original_value, fact.quote_redacted) == (
        None,
        None,
        None,
        False,
    )
    assert get(engine, Fact, profile.named_fact).value is not None
    # The statement citing the fact is kept (owner input 9); the run shows the exclusion.
    assert get(engine, AssessmentItem, profile.statement).text.startswith("Strength")
    with Session(engine) as db:
        (permission,) = db.scalars(select(CrawlPermission)).all()
        shown = excluded_sources(db, profile.organisation_id, [profile.run_id])
    assert (permission.domain, permission.decision, permission.suppression_hit) == (
        DOMAIN,
        "excluded",
        True,
    )
    assert shown == {profile.run_id: [{"domain": DOMAIN, "message": EXCLUSION_MESSAGE}]}
    assert status_of(client, entry_id) == {"status": "completed", "profiles_affected": 1}


def test_a_later_run_records_suppression_hit_and_does_not_contact_the_domain(
    client: TestClient, engine: Engine
) -> None:
    """Regression of the #17 path: the check stops before any request."""
    sign_in(client, engine, role="admin")
    add(client, "domain", DOMAIN)

    class NoNetwork:
        def __getattr__(self, name: str) -> Any:
            raise AssertionError("the suppressed domain was contacted")

    permission = check_domain(
        cast(Any, NoNetwork()),
        f"https://shop.{DOMAIN}/page",
        DatabaseSuppressionList(Database(None, engine)),
    )

    assert (permission.decision, permission.suppression_hit) == ("excluded", True)


# Demo profiles


def test_the_demo_profiles_are_covered(
    client: TestClient, engine: Engine, settings: Settings
) -> None:
    sign_in(client, engine, role="admin")
    with Session(engine) as db:
        demo = DemoProfile(
            position=1,
            supplier_name="Demo Supplies SA",
            run={"excluded_sources": []},
            facts=[
                {
                    "field": "shifts",
                    "value": "Three",
                    "quote": "three shifts",
                    "original_value": None,
                    "quote_redacted": False,
                    "source_url": f"https://{DOMAIN}/t",
                },
                {
                    "field": "cert",
                    "value": f"Signed by {NAME}",
                    "quote": f"by {NAME}",
                    "original_value": None,
                    "quote_redacted": False,
                    "source_url": "https://news.example/a",
                },
            ],
            assessment={"items": [{"text": f"Contact {NAME}.", "original_text": None}]},
            sources=[],
        )
        db.add(demo)
        db.commit()
        demo_id = demo.id

    name_id = add(client, "person_name", NAME)
    domain_id = add(client, "domain", DOMAIN)
    drain(engine, settings)

    stored = get(engine, DemoProfile, demo_id)
    shifts, cert = stored.facts
    assert (shifts["value"], shifts["quote"]) == (None, None)
    assert cert["value"] == f"Signed by {OMISSION}" and cert["quote"] == f"by {OMISSION}"
    assert cert["quote_redacted"] is True
    assert stored.assessment["items"][0]["text"] == f"Contact {OMISSION}."
    assert stored.run["excluded_sources"] == [{"domain": DOMAIN, "message": EXCLUSION_MESSAGE}]
    assert status_of(client, name_id)["profiles_affected"] == 1
    assert status_of(client, domain_id)["profiles_affected"] == 1


def card_dump(card: Any) -> bytes:
    """A fake PDF renderer (the real one needs Pango): it writes out what the card shows."""
    return json.dumps(
        {
            "facts": [[fact.field, fact.value, fact.quote, fact.author] for fact in card.facts],
            "excluded": [source.domain for source in card.run.excluded_sources],
        }
    ).encode()


def test_the_demo_pdf_served_after_the_job_shows_its_effects(
    engine: Engine, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """QA defect on #240: the demo PDF cache lives in the API process and the job runs in the
    worker; the PDF served after the job must still reflect it (real demo routes, real job)."""
    monkeypatch.setattr("app.demo.routes.render_pdf", card_dump)
    pdf_cache.clear()
    demo = finished_run(engine, settings)
    profile = build(engine, demo)[0]
    # A name that reached the demo copy (in a fact the domain entry does not touch).
    with Session(engine) as db:
        row = db.get(DemoProfile, profile.id)
        assert row is not None
        facts = [dict(fact) for fact in row.facts]
        named = next(fact for fact in facts if fact["field"] != "quality_management")
        named["value"] = f"Led by {NAME}"
        row.facts = facts
        db.commit()
    named_field = named["field"]
    client = make_client(settings=demo.settings, engine=engine)
    sign_in(client, engine, role="admin")
    pdf = f"/demo/profiles/{profile.id}/pdf"

    def served() -> dict[str, Any]:
        response = client.get(pdf)
        assert response.status_code == 200, response.text
        return dict(json.loads(response.content))

    def quality() -> list[Any]:
        return next(fact for fact in served()["facts"] if fact[0] == "quality_management")

    def value_of(field: str) -> Any:
        return next(fact for fact in served()["facts"] if fact[0] == field)[1]

    before = served()
    assert quality()[1] is not None and quality()[2] is not None
    assert value_of(named_field) == f"Led by {NAME}"
    assert before["excluded"] == []
    assert DEMO_AUTHOR not in json.dumps(before)  # the demo build strips the author
    assert served() == before  # cached: the same file again

    add(client, "domain", "registry.example")
    drain(engine, settings)

    after_domain = served()
    assert after_domain["excluded"] == ["registry.example"]
    assert quality()[1] is None and quality()[2] is None

    add(client, "person_name", NAME)
    drain(engine, settings)

    after_name = served()
    assert "Quennevic" not in json.dumps(after_name)
    assert value_of(named_field) == f"Led by {OMISSION}"
    assert after_name["excluded"] == ["registry.example"]
    pdf_cache.clear()


# Removal


def test_a_removal_restores_nothing(client: TestClient, engine: Engine, settings: Settings) -> None:
    sign_in(client, engine, role="admin")
    profile = Profile(engine)
    entry_id = add(client, "person_name", NAME)
    drain(engine, settings)

    response = client.request("DELETE", f"{PATH}/{entry_id}", json={"reason": "Withdrawn"})
    drain(engine, settings)

    assert response.status_code == 204
    assert NAME not in get(engine, Source, profile.named).redacted_text
    assert status_of(client, entry_id)["status"] == "completed"


# Failure


def test_a_failing_job_is_retried_a_bounded_number_of_times_and_logged_without_the_value(
    client: TestClient,
    engine: Engine,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    sign_in(client, engine, role="admin")
    entry_id = add(client, "person_name", NAME)
    calls: list[int] = []

    def broken(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        raise RuntimeError(f"could not redact {NAME}")

    monkeypatch.setattr(suppression_job, "apply_entries", broken)
    drain(engine, settings)

    assert len(calls) == MAX_ATTEMPTS
    assert status_of(client, entry_id) == {"status": "failed", "profiles_affected": None}
    with Session(engine) as db:
        (job,) = db.scalars(select(Job).where(Job.kind == SUPPRESSION_JOB)).all()
    assert job.state == "failed" and job.attempts == MAX_ATTEMPTS
    assert entry_id in caplog.text
    assert "quennevic" not in caplog.text.lower()


# End-of-run re-check


def test_a_source_stored_by_a_run_in_progress_is_covered_at_the_end_of_that_run(
    engine: Engine, settings: Settings
) -> None:
    organisation_id = create_organisation(engine)
    run_id = create_run(engine, organisation_id)
    stored: dict[str, uuid.UUID] = {}

    def collection(context: StageContext) -> None:
        # The source is stored, then the entries are added while the run is still going (their
        # jobs have already run over the existing profiles, before this source existed).
        stored["named"] = add_source(
            engine, organisation_id, context.run_id, "https://news.example/b", NAME_TEXT
        )
        stored["forum"] = add_source(
            engine, organisation_id, context.run_id, f"https://{DOMAIN}/x", "Forum text."
        )
        with Session(engine) as db:
            db.add_all(
                [
                    SuppressionEntry(kind="person_name", value=NAME, redaction_status="completed"),
                    SuppressionEntry(kind="domain", value=DOMAIN, redaction_status="completed"),
                ]
            )
            db.commit()

    stages = {**{stage: no_op for stage in RUN_STAGES}, "collection": collection}
    while work(engine, settings, stages=stages):
        pass

    assert get(engine, ProfileRun, run_id).status == "completed"
    with Session(engine) as db:
        named = db.get(Source, stored["named"])
        forum = db.get(Source, stored["forum"])
        assert named is not None and forum is not None
        assert NAME not in named.redacted_text
        assert forum.redacted_text == ""
        permission = db.scalars(
            select(CrawlPermission).where(CrawlPermission.run_id == run_id)
        ).one()
    assert permission.suppression_hit is True


# Later runs redact through the #19 gate


def test_a_later_run_redacts_the_name_through_the_redaction_gate(
    client: TestClient, engine: Engine
) -> None:
    sign_in(client, engine, role="admin")
    add(client, "person_name", NAME)
    gate = RedactionGate(database_suppressed_names(Database(None, engine)))

    redacted = gate.redact("Meet ORLA QUÉNNEVIC at the plant. Martinez stays.")

    assert "QU" not in redacted.text and OMISSION in redacted.text
    assert "Martinez stays." in redacted.text
