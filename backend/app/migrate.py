"""Alembic migrations, run from code (startup, tests) or from the command line.

The migration scripts live in `app/migrations` so that they ship in the image (the Dockerfile copies
`app/` only); no `alembic.ini` is needed at run time.

Command line, from `backend/` with DATABASE_URL set:

    uv run alembic upgrade head
    uv run alembic revision --autogenerate -m "short description"

A new migration's `down_revision` must be the current head: the test suite fails when there is
more than one head (two branches each added a migration) or when the models and the migrations
disagree.
"""

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection

MIGRATIONS_PATH = Path(__file__).resolve().parent / "migrations"


def alembic_config(connection: Connection | None = None) -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_PATH))
    if connection is not None:
        # Read by env.py: run on this connection instead of opening one from DATABASE_URL.
        config.attributes["connection"] = connection
    return config


def upgrade_to_head(connection: Connection) -> None:
    command.upgrade(alembic_config(connection), "head")


def unknown_revisions(connection: Connection) -> list[str]:
    """The database's current revisions that this version's code does not contain.

    Not empty when a newer version has already migrated the database. Every migration file is
    loaded, so a broken one raises here instead of looking like an unknown revision.
    """
    known = {script.revision for script in _scripts().walk_revisions()}
    return sorted(set(MigrationContext.configure(connection).get_current_heads()) - known)


def code_head() -> str | None:
    """The latest revision this version's code contains."""
    return _scripts().get_current_head()


def _scripts() -> ScriptDirectory:
    return ScriptDirectory.from_config(alembic_config())


def main() -> None:
    """`python -m app.migrate`: apply the migrations to the database named by DATABASE_URL.

    The deployment pipeline runs this as a job before a new version is deployed. No statement
    timeout applies (see `app/migrations/env.py`). Unlike the API's startup, it fails when the
    database is at a revision this version does not contain: at deployment that is a mistake (a
    missing migration file, or an old version deployed again), and the deployment must stop.
    """
    command.upgrade(alembic_config(), "head")


if __name__ == "__main__":
    main()
