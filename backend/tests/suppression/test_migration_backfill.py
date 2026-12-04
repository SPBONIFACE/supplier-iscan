"""#46 QA: entries added through #239 before the job existed are processed after the migration.

Invented names and domains only.
"""

import uuid
from collections.abc import Iterator
from decimal import Decimal

import pytest
from alembic import command
from sqlalchemy import Engine, text

from app.config import Settings
from app.db import Database, make_engine
from app.migrate import alembic_config, upgrade_to_head
from app.worker import work_once
from tests.db_support import temporary_database
from tests.support import LOCAL_ORIGIN

BEFORE_JOB = "d7b3e8f52a19"  # the revision before the job status columns


@pytest.fixture
def old_engine(server_url: str) -> Iterator[Engine]:
    with temporary_database(server_url) as url:
        engine = make_engine(url)
        with engine.connect() as connection:
            command.upgrade(alembic_config(connection), BEFORE_JOB)
            connection.commit()
        yield engine
        engine.dispose()


def test_active_entries_without_a_job_state_get_a_job_and_are_processed(
    old_engine: Engine,
) -> None:
    active, removed = uuid.uuid4(), uuid.uuid4()
    with old_engine.connect() as connection:
        connection.execute(
            text(
                "INSERT INTO suppression_entries (id, kind, value, reason, requested_at) "
                "VALUES (:active, 'person_name', 'Orla Quennevic', 'r', now()), "
                "(:removed, 'domain', 'annuaire.example', 'r', now())"
            ),
            {"active": active, "removed": removed},
        )
        connection.execute(
            text("UPDATE suppression_entries SET removed_at = now() WHERE id = :id"),
            {"id": removed},
        )
        connection.commit()

    with old_engine.connect() as connection:
        upgrade_to_head(connection)
        connection.commit()

    with old_engine.connect() as connection:
        rows = connection.execute(text("SELECT id, redaction_status FROM suppression_entries"))
        states: dict[uuid.UUID, str] = {row[0]: row[1] for row in rows}
        jobs = connection.execute(text("SELECT kind, payload, state FROM jobs")).all()
    assert states == {active: "pending", removed: "completed"}
    assert [(kind, payload["entry_id"], state) for kind, payload, state in jobs] == [
        ("suppression_entry", str(active), "queued")
    ]

    settings = Settings(
        database_url="unused: the engine is given",
        allowed_origins=(LOCAL_ORIGIN,),
        run_budget_eur=Decimal(5),
    )
    assert work_once(Database(None, old_engine), settings, "worker-1")

    with old_engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT redaction_status, redaction_profiles_affected "
                "FROM suppression_entries WHERE id = :id"
            ),
            {"id": active},
        ).one()
    assert tuple(row) == ("completed", 0)
