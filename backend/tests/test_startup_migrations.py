"""Startup and the migration job on a database that a newer version has already migrated.

The API starts (rollback; an old instance during a deployment); the job fails; any other migration
failure still stops startup.
"""

import logging
import shutil
from collections.abc import Iterator
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app import migrate
from app.auth.bootstrap import prepare_database
from app.config import Settings
from app.db import make_engine
from app.main import create_app
from app.migrate import alembic_config
from tests.db_support import temporary_database
from tests.support import LOCAL_ORIGIN

NEWER_REVISION = "ffffffffffff"  # a migration that only a newer version contains


def startup_settings() -> Settings:
    return Settings(
        database_url="unused: the engine is given",
        allowed_origins=(LOCAL_ORIGIN,),
        admin_email="admin@example.test",
        admin_password="first-start password",  # noqa: S106 - test credential
        run_budget_eur=Decimal(5),
    )


def current_revisions(engine: Engine) -> list[str]:
    with engine.connect() as connection:
        return list(connection.execute(text("SELECT version_num FROM alembic_version")).scalars())


@pytest.fixture
def empty_engine(server_url: str) -> Iterator[Engine]:
    with temporary_database(server_url) as url:
        engine = make_engine(url)
        yield engine
        engine.dispose()


@pytest.fixture
def newer_engine(empty_engine: Engine) -> Engine:
    """A database in use that a newer version has already migrated (an additive migration)."""
    prepare_database(empty_engine, startup_settings())
    with empty_engine.begin() as connection:
        connection.execute(text("ALTER TABLE users ADD COLUMN added_later text"))
        connection.execute(
            text("UPDATE alembic_version SET version_num = :revision"), {"revision": NEWER_REVISION}
        )
    return empty_engine


def test_the_previous_version_starts_on_a_database_migrated_by_a_newer_one(
    newer_engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    head = ScriptDirectory.from_config(alembic_config()).get_current_head()
    # The health check opens its own connection: it needs the plain form of the URL.
    url = newer_engine.url.set(drivername="postgresql").render_as_string(hide_password=False)
    app = create_app(settings=replace(startup_settings(), database_url=url), engine=newer_engine)

    with caplog.at_level(logging.WARNING, logger="app.auth.bootstrap"), TestClient(app) as client:
        assert client.get("/health").status_code == 200

    assert current_revisions(newer_engine) == [NEWER_REVISION]
    warnings = [r.getMessage() for r in caplog.records if r.name == "app.auth.bootstrap"]
    assert len(warnings) == 1
    assert NEWER_REVISION in warnings[0]
    assert str(head) in warnings[0]


def test_the_migration_command_fails_on_a_revision_it_does_not_know(
    newer_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", newer_engine.url.render_as_string(hide_password=False))

    with pytest.raises(CommandError, match=NEWER_REVISION):
        migrate.main()

    assert current_revisions(newer_engine) == [NEWER_REVISION]


def test_startup_applies_a_pending_migration(empty_engine: Engine) -> None:
    with empty_engine.connect() as connection:
        command.upgrade(alembic_config(connection), "head-1")
        connection.commit()

    prepare_database(empty_engine, startup_settings())

    head = ScriptDirectory.from_config(alembic_config()).get_current_head()
    assert current_revisions(empty_engine) == [head]


@pytest.mark.parametrize(
    "broken",
    [
        pytest.param("down_revision = 'missing00000'\n", id="parent-file-missing"),
        pytest.param("down_revision = PARENT\nraise RuntimeError('broken')\n", id="broken-file"),
        pytest.param(
            "down_revision = PARENT\ndef upgrade():\n    raise RuntimeError('broken')\n",
            id="failing-upgrade",
        ),
    ],
)
def test_startup_still_stops_on_a_broken_migration(
    empty_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    prepare_database(empty_engine, startup_settings())
    before = current_revisions(empty_engine)
    scripts = tmp_path / "migrations"
    shutil.copytree(migrate.MIGRATIONS_PATH, scripts, ignore=shutil.ignore_patterns("__pycache__"))
    (scripts / "versions" / "broken.py").write_text(
        f"PARENT = {before[0]!r}\nrevision = 'eeeeeeeeeeee'\n{broken}"
    )
    monkeypatch.setattr(migrate, "MIGRATIONS_PATH", scripts)

    with pytest.raises((CommandError, RuntimeError, KeyError)):
        prepare_database(empty_engine, startup_settings())

    assert current_revisions(empty_engine) == before
