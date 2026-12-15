"""The completeness scan of #43, a reusable test helper (Part B and #45 call it too).

It reads the same Data-class list as the deletion functions (`app.deletion.data_classes`):

- `linked_rows`: rows of every data class still linked to the deleted runs (run content by run
  id; identity data by the identity records those runs had);
- `organisation_rows`: rows of every data class still owned by an organisation;
- `rows_mentioning`: every row of every table of the schema (job payloads, usage events, LLM
  usage and deletion requests included) whose values contain a supplier's legal name or website
  domain, case-insensitively.

`assert_profile_deleted` and `assert_organisation_deleted` combine them with the checks of the
deleted-run record (`deleted_at` set, no identity link).
"""

import json
import uuid
from collections.abc import Iterable
from typing import Any

from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

import app.models  # noqa: F401 - registers every table on Base.metadata
from app.db import Base
from app.deletion.data_classes import DATA_CLASSES, IDENTITY_DATA, RUN_CONTENT
from app.models import ProfileRun


def _count(db: Session, model: Any, *conditions: Any) -> int:
    return int(db.scalar(select(func.count()).select_from(model).where(*conditions)) or 0)


def linked_rows(
    engine: Engine, run_ids: Iterable[uuid.UUID], identity_ids: Iterable[uuid.UUID]
) -> dict[str, int]:
    runs, identities = list(run_ids), list(identity_ids)
    with Session(engine) as db:
        found = {dc.key: _count(db, dc.model, dc.link.in_(runs)) for dc in RUN_CONTENT}
        found |= {dc.key: _count(db, dc.model, dc.link.in_(identities)) for dc in IDENTITY_DATA}
    return {key: count for key, count in found.items() if count}


def organisation_rows(engine: Engine, organisation_id: uuid.UUID) -> dict[str, int]:
    with Session(engine) as db:
        found = {
            dc.key: _count(db, dc.model, dc.model.organisation_id == organisation_id)
            for dc in DATA_CLASSES
        }
    return {key: count for key, count in found.items() if count}


def rows_mentioning(engine: Engine, needles: Iterable[str]) -> list[str]:
    """`table: row` for every row of any table that contains one of the needles."""
    wanted = [needle.casefold() for needle in needles if needle]
    hits: list[str] = []
    with engine.connect() as connection:
        for table in Base.metadata.sorted_tables:
            for row in connection.execute(select(table)).mappings():
                text = json.dumps(dict(row), default=str, ensure_ascii=False).casefold()
                if any(needle in text for needle in wanted):
                    hits.append(f"{table.name}: {row.get('id', '?')}")
    return hits


def deleted_records(engine: Engine, run_ids: Iterable[uuid.UUID]) -> list[str]:
    """Problems of the deleted-run records: each must exist, with `deleted_at` and no identity."""
    runs = list(run_ids)
    problems: list[str] = []
    with Session(engine) as db:
        rows = {
            run.id: run for run in db.scalars(select(ProfileRun).where(ProfileRun.id.in_(runs)))
        }
    for run_id in runs:
        run = rows.get(run_id)
        if run is None:
            problems.append(f"{run_id}: the record is gone")
        elif run.deleted_at is None or run.identity_id is not None:
            problems.append(f"{run_id}: deleted_at={run.deleted_at}, identity={run.identity_id}")
    return problems


def assert_profile_deleted(
    engine: Engine,
    run_ids: Iterable[uuid.UUID],
    identity_ids: Iterable[uuid.UUID],
    needles: Iterable[str],
) -> None:
    runs = list(run_ids)
    assert deleted_records(engine, runs) == []
    assert linked_rows(engine, runs, identity_ids) == {}
    assert rows_mentioning(engine, needles) == []


def assert_organisation_deleted(
    engine: Engine, organisation_id: uuid.UUID, needles: Iterable[str]
) -> None:
    with Session(engine) as db:
        runs = list(
            db.scalars(select(ProfileRun.id).where(ProfileRun.organisation_id == organisation_id))
        )
    assert deleted_records(engine, runs) == []
    assert organisation_rows(engine, organisation_id) == {}
    assert rows_mentioning(engine, needles) == []
