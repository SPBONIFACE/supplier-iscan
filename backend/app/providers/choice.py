"""The administrator's choice of configuration per role (#48; spec, Data model: ProviderSetting).

The choice is read from the database each time it is needed, never cached, so that the API and the
workers follow a save without a restart. A run records the configurations in effect when it is
started and keeps them until it is finished (`record_on_run`, `providers_for_run`); a draft
requested on a finished run uses the choice then in effect (`app.assessment.drafting`).
"""

from collections.abc import Mapping

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import Database
from app.models import ProfileRun, ProviderSetting
from app.providers.catalogue import ROLES, ProviderCatalogue, Role
from app.providers.registry import Providers


def latest_settings(db: Session) -> dict[Role, ProviderSetting]:
    """The latest change of each role that has one. One statement: both roles from one state."""
    rows = db.scalars(
        select(ProviderSetting)
        .distinct(ProviderSetting.role)
        .order_by(ProviderSetting.role, ProviderSetting.seq.desc())
    )
    return {row.role: row for row in rows}  # type: ignore[misc]  # constrained by the table


def saved_choices(db: Session) -> dict[Role, str]:
    """The configuration chosen for each role; a role on the configuration default is absent."""
    return {
        role: row.provider_config_id
        for role, row in latest_settings(db).items()
        if row.provider_config_id is not None
    }


class DatabaseChoices:
    """The reader `Providers` is given (`app.main.load_providers`)."""

    def __init__(self, database: Database) -> None:
        self._database = database

    def __call__(self) -> Mapping[Role, str]:
        with self._database.session() as db:
            return saved_choices(db)


def record_on_run(db: Session, run: ProfileRun, catalogue: ProviderCatalogue) -> None:
    """Write on a run being started the configurations in effect, in its transaction."""
    chosen = saved_choices(db)
    effective = {role: chosen.get(role) or catalogue.default_for(role) for role in ROLES}
    run.retrieval_config_id = effective["retrieval"]
    run.structuring_config_id = effective["structuring"]
    run.retrieval_config_chosen = "retrieval" in chosen


def providers_for_run(providers: Providers, run: ProfileRun) -> Providers:
    """The view of `providers` that a run that is not finished calls."""
    return providers.pinned(
        {"retrieval": run.retrieval_config_id, "structuring": run.structuring_config_id},
        retrieval_chosen=bool(run.retrieval_config_chosen),
    )
