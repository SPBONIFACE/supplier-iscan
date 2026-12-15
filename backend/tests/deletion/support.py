"""A full profile for the deletion tests (#43): every data class of the Data-class list holds a
row, and every row that can mention the supplier mentions its legal name or its website domain,
so that the completeness scan (`tests/deletion/completeness.py`) has something to find.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.buyer.values import StoredContext, dump_context, dump_criteria
from app.db import utc_now
from app.models import (
    AssessmentItem,
    BuyerInput,
    CrawlPermission,
    Fact,
    IdentitySession,
    ProfileRun,
    RunFailure,
    Source,
    SupplierIdentity,
)
from app.models.buyer import BUYER_CONTEXT, FIT_CRITERIA
from tests.runs_support import add_usage

FETCHED = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


@dataclass(frozen=True)
class Profile:
    run_id: uuid.UUID
    identity_id: uuid.UUID
    session_id: uuid.UUID
    fact_id: uuid.UUID
    statement_id: uuid.UUID
    legal_name: str
    domain: str

    @property
    def needles(self) -> tuple[str, str]:
        return (self.legal_name, self.domain)


def _identity(
    db: Session, organisation_id: uuid.UUID, legal_name: str, domain: str
) -> SupplierIdentity:
    identity = SupplierIdentity(
        organisation_id=organisation_id,
        legal_name=legal_name,
        website=f"https://www.{domain}/",
        country="DE",
        sector="Industrial valves",
        registry_ids={"lei": "5299000000000000ZZ01"},
        confirmed_at=utc_now(),
    )
    db.add(identity)
    db.flush()
    return identity


def _chat(
    db: Session, organisation_id: uuid.UUID, legal_name: str, identity_id: uuid.UUID | None
) -> IdentitySession:
    session = IdentitySession(
        organisation_id=organisation_id,
        name=legal_name,
        hints={"website": None, "country": "DE", "sector": None},
        profile_language="en",
        ui_language="en",
        transcript=[
            {
                "id": "turn-1",
                "role": "user",
                "kind": "text",
                "text": f"{legal_name}, the valve maker",
                "candidate": None,
                "created_at": "2026-12-01T09:00:00+00:00",
            }
        ],
        candidates=[{"candidate": {"id": "gleif:1", "legal_name": legal_name}}],
        registries={"gleif": "ok"},
        identity_id=identity_id,
    )
    db.add(session)
    db.flush()
    return session


def add_identity_chat(
    engine: Engine,
    organisation_id: uuid.UUID,
    legal_name: str,
    identity_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """An identity chat; unconfirmed (no identity record) unless `identity_id` is given."""
    with Session(engine) as db:
        session = _chat(db, organisation_id, legal_name, identity_id)
        db.commit()
        return session.id


def add_content(
    engine: Engine,
    organisation_id: uuid.UUID,
    run_id: uuid.UUID,
    legal_name: str,
    domain: str,
) -> tuple[uuid.UUID, uuid.UUID]:
    """A row of every data class of a run's content; returns the fact id and the statement id."""
    url = f"https://www.{domain}/about"
    with Session(engine) as db:
        source = Source(
            organisation_id=organisation_id,
            run_id=run_id,
            url=url,
            fetched_at=FETCHED,
            content_type="text/html",
            redacted_text=f"{legal_name} makes valves since 1950.",
            author=None,
        )
        db.add(source)
        db.flush()
        fact = Fact(
            organisation_id=organisation_id,
            run_id=run_id,
            section="company_overview",
            field="founding_year",
            status="proposed",
            value="1950",
            quote=f"{legal_name} makes valves since 1950.",
            source_id=source.id,
            source_url=url,
            source_type="supplier_claim",
            publisher=domain,
            fetched_at=FETCHED,
        )
        statement = AssessmentItem(
            organisation_id=organisation_id,
            run_id=run_id,
            position=0,
            kind="strength",
            text=f"{legal_name} has a long track record.",
            provider="google",
            model_id="model-1",
            model_version="2026-09",
            prompt_id="assessment",
            prompt_version="3",
            generated_at=FETCHED,
            status="ai_draft",
        )
        db.add_all([fact, statement])
        db.add_all(
            [
                BuyerInput(
                    organisation_id=organisation_id,
                    run_id=run_id,
                    field=FIT_CRITERIA,
                    text=dump_criteria([f"Second source next to {legal_name}"]),
                    updated_at=FETCHED,
                ),
                BuyerInput(
                    organisation_id=organisation_id,
                    run_id=run_id,
                    field=BUYER_CONTEXT,
                    text=dump_context(
                        StoredContext(relationship="incumbent", notes=f"{legal_name} since 2019")
                    ),
                    updated_at=FETCHED,
                ),
                BuyerInput(
                    organisation_id=organisation_id,
                    run_id=run_id,
                    field="notes",
                    text=f"Met {legal_name} at the fair.",
                    updated_at=FETCHED,
                ),
                RunFailure(
                    organisation_id=organisation_id,
                    run_id=run_id,
                    position=0,
                    url=f"https://www.{domain}/careers",
                    strategy="website",
                    kind="timeout",
                    message="The page did not answer in time.",
                ),
                CrawlPermission(
                    organisation_id=organisation_id,
                    run_id=run_id,
                    domain=f"www.{domain}",
                    robots_result="found",
                    decision="allowed",
                    checked_at=FETCHED,
                ),
            ]
        )
        db.commit()
        return fact.id, statement.id


def full_profile(
    engine: Engine,
    organisation_id: uuid.UUID,
    legal_name: str = "Zephyrine Valves GmbH",
    domain: str = "zephyrine-valves.example",
    status: str = "completed",
    identity_id: uuid.UUID | None = None,
    enqueue: bool = False,
) -> Profile:
    """A run with its identity record, the chat that led to it, a row of every content class,
    two LLM usage rows and (with `enqueue`) its queue job. `identity_id` reuses a record."""
    with Session(engine) as db:
        if identity_id is None:
            identity = _identity(db, organisation_id, legal_name, domain)
            session = _chat(db, organisation_id, legal_name, identity.id)
            identity_id, session_id = identity.id, session.id
        else:
            session_id = _chat(db, organisation_id, legal_name, identity_id).id
        run = ProfileRun(
            organisation_id=organisation_id,
            identity_id=identity_id,
            status=status,
            stage="assessment" if status == "completed" else "collection",
            finished_at=utc_now() if status == "completed" else None,
        )
        db.add(run)
        db.flush()
        if enqueue:
            from app import queue
            from app.runs.executor import RUN_JOB

            queue.enqueue(db, RUN_JOB, {"run_id": str(run.id)})
        db.commit()
        run_id = run.id
    fact_id, statement_id = add_content(engine, organisation_id, run_id, legal_name, domain)
    add_usage(engine, organisation_id, run_id)
    return Profile(run_id, identity_id, session_id, fact_id, statement_id, legal_name, domain)
