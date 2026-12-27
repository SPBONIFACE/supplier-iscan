"""Alembic migrations: one head, reversible, and in step with the models."""

import uuid
from collections.abc import Iterator

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, inspect, text

from app.auth.bootstrap import prepare_database
from app.config import Settings
from app.db import Base, make_engine
from app.migrate import alembic_config, upgrade_to_head
from tests.db_support import temporary_database
from tests.support import LOCAL_ORIGIN

TABLES = {"organisations", "users", "sessions", "usage_events", "invitations"}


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
    settings = Settings(
        database_url="unused: the engine is given",
        allowed_origins=(LOCAL_ORIGIN,),
        admin_email="admin@example.test",
        admin_password="first-start password",  # noqa: S106 - test credential
    )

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


def test_the_run_fault_columns_migrate_over_existing_runs(empty_engine: Engine) -> None:
    """#48: additive and nullable; the previous version's writes still work, and it reverses."""

    def move(direction: str, revision: str) -> None:
        with empty_engine.connect() as connection:
            getattr(command, direction)(alembic_config(connection), revision)
            connection.commit()

    insert = text(
        "INSERT INTO profile_runs (id, organisation_id, status, stage, stop_requested, "
        "counts_against_quota, uncovered_sections) "
        "VALUES (:id, :organisation, 'failed', 'collection', false, true, '[]')"
    )
    organisation = uuid.uuid4()

    def add_run() -> None:
        with empty_engine.begin() as connection:
            connection.execute(insert, {"id": uuid.uuid4(), "organisation": organisation})

    columns = {"error_code", "error_provider", "error_config_id", "errored_at"}

    def present() -> set[str]:
        return columns & {c["name"] for c in inspect(empty_engine).get_columns("profile_runs")}

    move("upgrade", "d4b7e9a1c360")
    with empty_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO organisations (id, name, status) VALUES (:id, 'Northwind', 'active')"
            ),
            {"id": organisation},
        )
    add_run()

    move("upgrade", "head")
    assert present() == columns
    add_run()  # as the previous version writes, naming none of the new columns
    move("downgrade", "d4b7e9a1c360")
    assert present() == set()
    move("upgrade", "head")

    with empty_engine.connect() as connection:
        rows = connection.execute(text("SELECT error_code, errored_at FROM profile_runs")).all()
    assert [tuple(row) for row in rows] == [(None, None), (None, None)]
