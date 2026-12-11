"""Acceptances (openapi.yaml, tags `acceptances` and `admin`; spec F7, Security model; #41).

    POST /me/acceptances                       accept the current account-use rules
    GET  /me/acceptances                       the organisation's acceptances
    GET  /me/acceptances/{id}                  one of them (404 for another organisation's)
    GET  /admin/organisations/{id}/acceptances administrator: an organisation's acceptances

Acceptances are create-only: there is no route to edit or delete one. `POST /me/acceptances` is
the one member route reachable before accepting (with `GET /auth/me`, `POST /auth/logout`, the
activation routes and the public documents): it checks the session and that the organisation is
active (the account-use rules come only after activation), not the rules themselves.
"""

import logging
import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert

from app.auth.access import OWN_ACCOUNT
from app.auth.dependencies import ActivatedPrincipal, require_administrator
from app.db import DbSession
from app.documents.service import current_version
from app.errors import not_found, parse_resource_id
from app.models import Acceptance, Organisation
from app.models.documents import ACCOUNT_RULES
from app.organisations.scope import OrganisationScoped

logger = logging.getLogger(__name__)

NOT_CURRENT = "This is not the current version of the account-use rules."

router = APIRouter(prefix="/me/acceptances", tags=["acceptances"])
admin_router = APIRouter(
    prefix="/admin/organisations",
    tags=["admin"],
    dependencies=[Depends(require_administrator)],
)


class AccountRulesAcceptanceCreate(BaseModel):
    """Mirrors components/schemas/AccountRulesAcceptanceCreate."""

    model_config = ConfigDict(extra="forbid")

    document_version_id: uuid.UUID
    language: Literal["en", "fr"]


class LegalEntityOut(BaseModel):
    """Mirrors components/schemas/LegalEntity."""

    model_config = ConfigDict(extra="forbid")

    legal_name: str
    country: str
    registration_id: str | None


class AcceptanceOut(BaseModel):
    """Mirrors components/schemas/Acceptance."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    kind: Literal["organisation", "account_rules"]
    organisation_id: uuid.UUID
    user_id: uuid.UUID
    legal_entity: LegalEntityOut | None
    authority_statement: str | None
    document_version_ids: list[uuid.UUID]
    language: Literal["en", "fr"]
    accepted_at: datetime


class AcceptanceList(BaseModel):
    """Mirrors components/schemas/AcceptanceList."""

    model_config = ConfigDict(extra="forbid")

    acceptances: list[AcceptanceOut]


def acceptance_out(acceptance: Acceptance) -> AcceptanceOut:
    return AcceptanceOut.model_validate(
        {
            "id": acceptance.id,
            "kind": acceptance.kind,
            "organisation_id": acceptance.organisation_id,
            "user_id": acceptance.user_id,
            "legal_entity": acceptance.legal_entity,
            "authority_statement": acceptance.authority_statement,
            "document_version_ids": acceptance.document_version_ids,
            "language": acceptance.language,
            "accepted_at": acceptance.accepted_at,
        }
    )


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=AcceptanceOut,
    dependencies=[OWN_ACCOUNT],
)
def accept_account_rules(
    body: AccountRulesAcceptanceCreate,
    principal: ActivatedPrincipal,
    response: Response,
    db: DbSession,
) -> AcceptanceOut | JSONResponse:
    current = current_version(db, ACCOUNT_RULES, body.language)
    if current is None or current.id != body.document_version_id:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "detail": NOT_CURRENT,
                "current_document_version_id": str(current.id) if current else None,
            },
        )

    # The unique index (user, versions) for account rules makes a second submission, even at the
    # same moment, insert nothing; it then answers with the record already there.
    inserted = db.scalar(
        insert(Acceptance)
        .values(
            id=uuid.uuid4(),
            organisation_id=principal.organisation_id,
            user_id=principal.user_id,
            kind=ACCOUNT_RULES,
            document_version_ids=[current.id],
            language=body.language,
        )
        .on_conflict_do_nothing(
            index_elements=["user_id", "document_version_ids"],
            index_where=text("kind = 'account_rules'"),
        )
        .returning(Acceptance.id)
    )
    db.commit()
    if inserted is None:
        response.status_code = status.HTTP_200_OK
    acceptance = db.scalar(
        select(Acceptance).where(
            Acceptance.user_id == principal.user_id,
            Acceptance.kind == ACCOUNT_RULES,
            Acceptance.document_version_ids == [current.id],
        )
    )
    if acceptance is None:  # pragma: no cover - the row exists once the insert has run
        raise not_found()
    if inserted is not None:
        logger.info(
            "Account-use rules %s accepted by user %s (acceptance %s)",
            current.id,
            principal.user_id,
            acceptance.id,
        )
    return acceptance_out(acceptance)


@router.get("", response_model=AcceptanceList)
def list_acceptances(scope: OrganisationScoped, db: DbSession) -> AcceptanceList:
    rows = db.scalars(
        scope.select(Acceptance).order_by(Acceptance.accepted_at.desc(), Acceptance.id.desc())
    ).all()
    return AcceptanceList(acceptances=[acceptance_out(row) for row in rows])


@router.get("/{id}", response_model=AcceptanceOut)
def get_acceptance(id: str, scope: OrganisationScoped, db: DbSession) -> AcceptanceOut:
    return acceptance_out(scope.get(db, Acceptance, id))


@admin_router.get("/{id}/acceptances", response_model=AcceptanceList)
def list_organisation_acceptances(id: str, db: DbSession) -> AcceptanceList:
    organisation_id = parse_resource_id(id)
    if db.scalar(select(Organisation.id).where(Organisation.id == organisation_id)) is None:
        raise not_found()
    rows = db.scalars(
        select(Acceptance)
        .where(Acceptance.organisation_id == organisation_id)
        .order_by(Acceptance.accepted_at.desc(), Acceptance.id.desc())
    ).all()
    return AcceptanceList(acceptances=[acceptance_out(row) for row in rows])
