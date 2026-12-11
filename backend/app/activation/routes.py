"""Organisation activation, renewal and accepted package (openapi.yaml, tags `organisation` and
`admin`; spec F7, Flow 2 step 2; #41).

    GET  /organisation/activation?lang=           what the activation or renewal screen shows
    POST /organisation/activation                 accept the organisation documents: active
    GET  /admin/organisations/{id}/acceptance-package  administrator: the accepted package (ZIP)

The activation routes take the organisation from the session, never from the client, and check
the session only: they are how a member of an organisation that is not active gets past the 403
`organisation_not_activated` / `organisation_acceptance_renewal_required`. On a self-hosted
instance organisations are active from creation and both answer 409.

The first activation is for the organisation's representative only (`app.activation.service.
representative_email`; other members get 403 `not_organisation_representative`); a renewal may be
confirmed by any member (owner decision, 11 Dec 2026).

An acceptance is create-only. Activation records one `Acceptance` of kind `organisation` and sets
the organisation `active`; from `pending_activation` it also starts the access period (the
organisation's configured `access_period_days`, or a later end the administrator already set while
pending), from `acceptance_renewal_required` it leaves the access period unchanged.
"""

import logging
import unicodedata
import uuid
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints
from sqlalchemy import select

from app.acceptances.routes import AcceptanceOut, LegalEntityOut, acceptance_out
from app.activation.package import build_package
from app.activation.service import (
    ORGANISATION,
    accepted_versions,
    changed_documents,
    current_set,
    is_representative,
    latest_acceptance,
    lock_organisation_documents,
)
from app.activation.state import ACTIVE, PENDING, RENEWAL_REQUIRED
from app.activation.statement import authority_statements
from app.auth.access import OWN_ACCOUNT
from app.auth.dependencies import Principal, SessionPrincipal, require_administrator
from app.countries import is_country_code
from app.db import DbSession, utc_now
from app.documents.routes import DocumentVersionOut, version_out
from app.documents.service import ContentUnavailable, stored_content
from app.errors import SERVICE_UNAVAILABLE, InvalidField, not_found, parse_resource_id
from app.models import Acceptance, Organisation
from app.settings_dependency import CurrentSettings

logger = logging.getLogger(__name__)

Language = Literal["en", "fr"]
OrganisationDocumentKind = Literal["terms", "data_processing"]
Statements = Annotated[dict[str, str], Depends(authority_statements)]

SELF_HOSTED = "Organisations on this instance need no activation."
ALREADY_ACTIVE = "This organisation is already active."
NOT_CURRENT = "These are not the current versions of the organisation documents."
NOT_PUBLISHED = "A document to accept is not published in this language."
AUTHORITY_NOT_CONFIRMED = "Confirm your authority to accept on behalf of the organisation."
UNKNOWN_COUNTRY = "Country is not valid."
CONTROL_CHARACTER = "Must not contain control characters."
NOT_ACTIVATED_YET = "This organisation has not been activated yet."
NOT_REPRESENTATIVE = "Only your organisation's representative can activate it."
NOT_REPRESENTATIVE_REASON = "not_organisation_representative"

router = APIRouter(prefix="/organisation/activation", tags=["organisation"])
admin_router = APIRouter(
    prefix="/admin/organisations",
    tags=["admin"],
    dependencies=[Depends(require_administrator)],
)


class LegalEntityInput(BaseModel):
    """Mirrors components/schemas/LegalEntityInput."""

    model_config = ConfigDict(extra="forbid")

    legal_name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)
    ]
    country: Annotated[str, StringConstraints(pattern=r"^[A-Za-z]{2}$")]
    registration_id: (
        Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] | None
    ) = None


class OrganisationActivationCreate(BaseModel):
    """Mirrors components/schemas/OrganisationActivationCreate."""

    model_config = ConfigDict(extra="forbid")

    legal_entity: LegalEntityInput
    language: Language
    document_version_ids: Annotated[list[uuid.UUID], Field(min_length=1, max_length=10)]
    authority_confirmed: StrictBool


class OrganisationDocumentOut(BaseModel):
    """Mirrors components/schemas/OrganisationDocument."""

    model_config = ConfigDict(extra="forbid")

    kind: OrganisationDocumentKind
    document: DocumentVersionOut | None


class ChangedDocumentOut(BaseModel):
    """Mirrors components/schemas/ChangedDocument."""

    model_config = ConfigDict(extra="forbid")

    kind: OrganisationDocumentKind
    accepted: DocumentVersionOut
    current: DocumentVersionOut


class ActivationRenewalOut(BaseModel):
    """Mirrors components/schemas/ActivationRenewal."""

    model_config = ConfigDict(extra="forbid")

    accepted_at: datetime
    language: Language
    changed: list[ChangedDocumentOut]


class OrganisationActivationOut(BaseModel):
    """Mirrors components/schemas/OrganisationActivation."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["pending_activation", "active", "acceptance_renewal_required"]
    can_confirm: bool
    language: Language
    documents: list[OrganisationDocumentOut]
    complete: bool
    authority_statement: str
    legal_entity: LegalEntityOut | None
    renewal: ActivationRenewalOut | None


def _conflict(detail: str, current_ids: list[uuid.UUID]) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content={
            "detail": detail,
            "current_document_version_ids": [str(version_id) for version_id in current_ids],
        },
    )


def _own_organisation(db: DbSession, organisation_id: uuid.UUID, *, lock: bool) -> Organisation:
    query = select(Organisation).where(Organisation.id == organisation_id)
    if lock:
        query = query.with_for_update()
    organisation = db.scalar(query)
    if organisation is None:  # a user always has an organisation; kept as the generic 404
        raise not_found()
    return organisation


def _renewal(db: DbSession, acceptance: Acceptance) -> ActivationRenewalOut:
    return ActivationRenewalOut.model_validate(
        {
            "accepted_at": acceptance.accepted_at,
            "language": acceptance.language,
            "changed": [
                {
                    "kind": change.kind,
                    "accepted": version_out(change.accepted, current=False),
                    "current": version_out(change.current, current=True),
                }
                for change in changed_documents(db, acceptance)
            ],
        }
    )


def _may_confirm(db: DbSession, organisation: Organisation, principal: Principal) -> bool:
    """The first activation is for the representative only; a renewal for any member (owner
    decision, 11 Dec 2026); nothing to confirm while active."""
    if organisation.status == PENDING:
        return is_representative(db, organisation.id, principal.email, utc_now())
    return organisation.status == RENEWAL_REQUIRED


@router.get("", response_model=OrganisationActivationOut, dependencies=[OWN_ACCOUNT])
def get_organisation_activation(
    lang: Language,
    principal: SessionPrincipal,
    db: DbSession,
    settings: CurrentSettings,
    statements: Statements,
) -> OrganisationActivationOut | JSONResponse:
    if settings.organisations_skip_activation:
        return _conflict(SELF_HOSTED, [])
    organisation = _own_organisation(db, principal.organisation_id, lock=False)
    documents = current_set(db, lang)
    latest = latest_acceptance(db, organisation.id)
    renewal = (
        _renewal(db, latest)
        if organisation.status == RENEWAL_REQUIRED and latest is not None
        else None
    )
    return OrganisationActivationOut.model_validate(
        {
            "status": organisation.status,
            "can_confirm": _may_confirm(db, organisation, principal),
            "language": lang,
            "documents": [
                {
                    "kind": kind,
                    "document": version_out(version, current=True) if version else None,
                }
                for kind, version in documents
            ],
            "complete": all(version is not None for _, version in documents),
            "authority_statement": statements[lang],
            "legal_entity": latest.legal_entity if latest is not None else None,
            "renewal": renewal,
        }
    )


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=AcceptanceOut,
    dependencies=[OWN_ACCOUNT],
)
def activate_organisation(
    body: OrganisationActivationCreate,
    principal: SessionPrincipal,
    db: DbSession,
    settings: CurrentSettings,
    statements: Statements,
) -> AcceptanceOut | JSONResponse:
    if not body.authority_confirmed:
        raise InvalidField("authority_confirmed", AUTHORITY_NOT_CONFIRMED)
    if not is_country_code(body.legal_entity.country):
        raise InvalidField("country", UNKNOWN_COUNTRY)
    # Surrounding whitespace is already trimmed (StringConstraints); a control character left in
    # the value would reach the acceptance, acceptance.json and the screens, so it is refused.
    if _has_control_character(body.legal_entity.legal_name):
        raise InvalidField("legal_name", CONTROL_CHARACTER)
    if _has_control_character(body.legal_entity.registration_id):
        raise InvalidField("registration_id", CONTROL_CHARACTER)
    if settings.organisations_skip_activation:
        return _conflict(SELF_HOSTED, [])

    # One after the other with any publication of an organisation document, then with any other
    # confirmation for this organisation (row lock): two confirmations at the same moment record
    # one acceptance, the second sees the organisation active.
    lock_organisation_documents(db)
    organisation = _own_organisation(db, principal.organisation_id, lock=True)
    conflict: tuple[str, list[uuid.UUID]] | None = None
    documents = current_set(db, body.language)
    current_ids = [version.id for _, version in documents if version is not None]
    submitted = body.document_version_ids
    if organisation.status == ACTIVE:
        conflict = (ALREADY_ACTIVE, [])
    elif not _may_confirm(db, organisation, principal):
        db.rollback()  # releases the locks at once; nothing was written
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={"detail": NOT_REPRESENTATIVE, "reason": NOT_REPRESENTATIVE_REASON},
        )
    elif len(current_ids) != len(documents):
        conflict = (NOT_PUBLISHED, current_ids)
    elif len(submitted) != len(current_ids) or set(submitted) != set(current_ids):
        conflict = (NOT_CURRENT, current_ids)
    if conflict is not None:
        db.rollback()  # releases the locks at once; nothing was written
        return _conflict(*conflict)

    now = utc_now()
    starting = organisation.status == PENDING
    acceptance = Acceptance(
        id=uuid.uuid4(),
        organisation_id=organisation.id,
        user_id=principal.user_id,
        kind=ORGANISATION,
        legal_entity=_legal_entity(body.legal_entity),
        authority_statement=statements[body.language],
        document_version_ids=current_ids,
        language=body.language,
        accepted_at=now,
    )
    if starting and organisation.access_period_days is not None:
        organisation.access_ends_at = _access_end_at_activation(
            now + timedelta(days=organisation.access_period_days), organisation.access_ends_at
        )
    organisation.status = ACTIVE
    db.add(acceptance)
    db.commit()
    logger.info(
        "Organisation %s %s by user %s (acceptance %s)",
        organisation.id,
        "activated" if starting else "renewed its acceptance",
        principal.user_id,
        acceptance.id,
    )
    return acceptance_out(acceptance)


def _access_end_at_activation(period_end: datetime, admin_end: datetime | None) -> datetime:
    """The access period starts at activation (spec F7): activation time plus the configured
    period, unless an administrator already set a later end while the organisation was pending,
    which is kept (owner decision, 11 Dec 2026). With no configured period the caller changes
    nothing; a renewal leaves the end unchanged."""
    if admin_end is not None and admin_end > period_end:
        return admin_end
    return period_end


def _has_control_character(text: str | None) -> bool:
    return text is not None and any(unicodedata.category(char) == "Cc" for char in text)


def _legal_entity(entity: LegalEntityInput) -> dict[str, Any]:
    return {
        "legal_name": entity.legal_name,
        "country": entity.country.upper(),
        "registration_id": entity.registration_id or None,
    }


@admin_router.get("/{id}/acceptance-package", response_class=Response)
def get_acceptance_package(id: str, db: DbSession) -> Response:
    organisation_id = parse_resource_id(id)
    if db.scalar(select(Organisation.id).where(Organisation.id == organisation_id)) is None:
        raise not_found()
    acceptance = latest_acceptance(db, organisation_id)
    if acceptance is None:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT, content={"detail": NOT_ACTIVATED_YET}
        )
    try:
        documents = [
            (version, stored_content(db, version)) for version in accepted_versions(db, acceptance)
        ]
    except ContentUnavailable:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, detail=SERVICE_UNAVAILABLE
        ) from None
    if len(documents) != len(acceptance.document_version_ids):  # pragma: no cover - FK-less ids
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=SERVICE_UNAVAILABLE)
    logger.info("Accepted package of organisation %s built", organisation_id)
    return Response(
        content=build_package(acceptance, documents),
        media_type="application/zip",
        headers={
            "Content-Disposition": (
                f'attachment; filename="acceptance-package-{acceptance.id}.zip"'
            ),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )
