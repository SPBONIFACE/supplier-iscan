"""GET /comparison (openapi.yaml, tag `runs`): the facts of several of the organisation's runs,
field by field (spec F5).

Facts only, as the runs list them: no assessment, no score and no ranking (owner decision D-073,
5 Nov 2026), so a natural-person supplier's "Not assessed" cannot appear here as a gap or a lower
value. One id that is unknown or another organisation's makes the whole request answer the one 404,
with no partial data. A hosted administrator gets 403 `members_only` (#203).
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from app.crawl.store import excluded_sources
from app.db import DbSession
from app.errors import InvalidField, not_found, parse_resource_id
from app.extraction.settings import load_extraction_settings
from app.list_fields import grouped
from app.models import Fact, ProfileRun, SupplierIdentity
from app.models.runs import FINISHED_STATUSES
from app.organisations.scope import MemberContentScoped
from app.profile_definition import ProfileDefinition
from app.runs.routes import (
    FactOut,
    RunOut,
    _run_out,
    fact_out,
    proposed_counts,
    user_emails,
)

router = APIRouter(prefix="/comparison", tags=["runs"])


class ComparisonRunOut(BaseModel):
    """Mirrors components/schemas/ComparisonRun."""

    model_config = ConfigDict(extra="forbid")

    run: RunOut
    facts: list[FactOut]


class ComparisonOut(BaseModel):
    """Mirrors components/schemas/Comparison."""

    model_config = ConfigDict(extra="forbid")

    items: list[ComparisonRunOut]


def _distinct(raw: list[str]) -> list[str]:
    seen: dict[str, None] = {}
    for value in raw:
        seen.setdefault(value.strip().lower(), None)
    return list(seen)


@router.get("", response_model=ComparisonOut)
def get_comparison(
    scope: MemberContentScoped,
    db: DbSession,
    request: Request,
    run_ids: Annotated[list[str], Query()],
) -> ComparisonOut:
    maximum: int = request.app.state.settings.comparison_max_profiles
    wanted = _distinct(run_ids)
    if not 2 <= len(wanted) <= maximum:
        raise InvalidField("run_ids", f"Choose between 2 and {maximum} different profiles.")
    # A malformed id is an unknown id; one that is not the caller's is the same 404.
    ids = list(dict.fromkeys(parse_resource_id(value) for value in wanted))
    found = {
        run.id: run for run in db.scalars(scope.select(ProfileRun).where(ProfileRun.id.in_(ids)))
    }
    if len(found) != len(ids):
        raise not_found()

    # Keyed by the runs' `identity_id`, which is null only for a deleted run (never found here).
    identities: dict[uuid.UUID | None, SupplierIdentity] = {
        identity.id: identity
        for identity in db.scalars(
            select(SupplierIdentity).where(
                SupplierIdentity.organisation_id == scope.organisation_id,
                SupplierIdentity.id.in_({run.identity_id for run in found.values()}),
            )
        )
    }
    excluded = excluded_sources(db, scope.organisation_id, ids)
    proposed = proposed_counts(db, scope.organisation_id, ids)
    # A run that has not finished shows no facts: its column reads "run in progress".
    finished = [run_id for run_id, run in found.items() if run.status in FINISHED_STATUSES]
    rows: dict[uuid.UUID, list[Fact]] = {run_id: [] for run_id in ids}
    for fact in db.scalars(scope.select(Fact).where(Fact.run_id.in_(finished))):
        rows[fact.run_id].append(fact)
    # By field id; a `list` field holds its entries by entry number (#230).
    stored = {run_id: grouped(facts, lambda fact: fact.field) for run_id, facts in rows.items()}
    emails = user_emails(db, scope, {fact.reviewed_by for facts in rows.values() for fact in facts})
    certsearch = load_extraction_settings().certsearch_url
    definition: ProfileDefinition = request.app.state.profile_definition

    items = []
    for run_id in ids:
        run = found[run_id]
        identity = identities.get(run.identity_id)
        group_name = identity.group_name if identity else None
        facts = [
            fact_out(fact, item.certification, certsearch, emails, group_name)
            for section in definition.sections
            for item in section.fields
            if item.kind == "fact"
            for fact in stored[run_id].get(item.id, [])
        ]
        items.append(
            ComparisonRunOut(
                run=_run_out(
                    db,
                    scope,
                    run,
                    identities.get(run.identity_id),
                    False,  # a hosted administrator never gets here (403)
                    excluded.get(run_id, []),
                    proposed.get(run_id, 0),
                ),
                facts=facts,
            )
        )
    return ComparisonOut(items=items)
