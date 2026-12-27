"""Alembic migrations: one head, reversible, and in step with the models."""

import logging
import shutil
from collections.abc import Iterator
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from fastapi.testclient import TestClient
from sqlalchemy import Engine, inspect, text

from app import migrate
from app.auth.bootstrap import prepare_database
from app.config import Settings
from app.db import Base, make_engine
from app.main import create_app
from app.migrate import alembic_config, upgrade_to_head
from tests.db_support import temporary_database
from tests.support import LOCAL_ORIGIN

TABLES = {"organisations", "users", "sessions", "usage_events", "invitations"}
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


def test_migrations_have_a_single_head() -> None:
    # Two branches that each add a migration on the same parent fail here, not in production.
    heads = ScriptDirectory.from_config(alembic_config()).get_heads()

    assert len(heads) == 1, f"several migration heads: {heads}"


def test_upgrade_downgrade_and_upgrade_again(empty_engine: Engine) -> None:
    with empty_engine.connect() as connection:
        upgrade_to_head(connection)
        connection.commit()
    assert TABLES <= set(inspect(empty_engine).get_table_names())

    with empty_engine.connect() as connection:
        command.downgrade(alembic_config(connection), "base")
        connection.commit()
    assert set(inspect(empty_engine).get_table_names()) <= {"alembic_version"}

    with empty_engine.connect() as connection:
        upgrade_to_head(connection)
        connection.commit()
    assert TABLES <= set(inspect(empty_engine).get_table_names())


def test_models_match_the_migrations(empty_engine: Engine) -> None:
    with empty_engine.connect() as connection:
        upgrade_to_head(connection)
        connection.commit()
        context = MigrationContext.configure(
            connection, opts={"compare_type": True, "compare_server_default": True}
        )
        differences = compare_metadata(context, Base.metadata)

    assert differences == [], "models changed without a migration: run alembic --autogenerate"


def test_startup_migrates_an_empty_database_and_creates_the_administrator(
    empty_engine: Engine,
) -> None:
    settings = startup_settings()

    prepare_database(empty_engine, settings)
    prepare_database(empty_engine, settings)  # a restart is a no-op

    assert TABLES <= set(inspect(empty_engine).get_table_names())
    with empty_engine.connect() as connection:
        users = connection.exec_driver_sql("SELECT role FROM users").all()
    assert [row.role for row in users] == ["admin"]


def test_the_migration_command_applies_the_migrations_to_database_url(
    empty_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.migrate import main

    monkeypatch.setenv("DATABASE_URL", empty_engine.url.render_as_string(hide_password=False))

    main()
    main()  # a second run changes nothing

    assert TABLES <= set(inspect(empty_engine).get_table_names())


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


def test_existing_runs_take_the_language_of_their_latest_chat(empty_engine: Engine) -> None:
    ids = {name: f"00000000-0000-0000-0000-00000000000{n}" for n, name in enumerate("oabrsxyz")}
    with empty_engine.connect() as connection:
        command.upgrade(alembic_config(connection), "c7d1f4a82e56")
        connection.execute(
            text("INSERT INTO organisations (id, name, status) VALUES (:o, 'Org', 'active')"), ids
        )
        for identity in "ab":
            connection.execute(
                text(
                    "INSERT INTO supplier_identities (id, organisation_id, legal_name, "
                    "registry_ids, natural_person) VALUES (:i, :o, 'Acme', '{}', false)"
                ),
                {"i": ids[identity], "o": ids["o"]},
            )
        for session, language, day in (("x", "en", 1), ("y", "fr", 2)):
            connection.execute(
                text(
                    "INSERT INTO identity_sessions (id, organisation_id, name, hints, transcript, "
                    "candidates, registries, profile_language, ui_language, identity_id, "
                    "created_at) VALUES (:s, :o, 'Acme', '{}', '[]', '[]', '{}', :l, 'en', :a, :d)"
                ),
                {
                    "s": ids[session],
                    "o": ids["o"],
                    "a": ids["a"],
                    "l": language,
                    "d": f"2026-12-0{day}",
                },
            )
        for run, identity in (("r", "a"), ("s", "b")):
            connection.execute(
                text(
                    "INSERT INTO profile_runs (id, organisation_id, identity_id, status, stage, "
                    "stop_requested, counts_against_quota, uncovered_sections) "
                    "VALUES (:r, :o, :i, 'completed', 'assessment', false, true, '[]')"
                ),
                {"r": ids[run], "o": ids["o"], "i": ids[identity]},
            )
        upgrade_to_head(connection)
        rows = connection.execute(text("SELECT id, profile_language FROM profile_runs")).all()

    assert {str(row.id): row.profile_language for row in rows} == {ids["r"]: "fr", ids["s"]: "en"}
