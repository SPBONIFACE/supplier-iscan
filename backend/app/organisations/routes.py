"""Administrator endpoints for organisations (openapi.yaml, tag `admin`; spec Flow 2, F7).

    POST  /admin/organisations       create, with its limits and a first invitation
    GET   /admin/organisations       list, with usage, cost and errors
    GET   /admin/organisations/{id}  one organisation, with its invitations and members
    PATCH /admin/organisations/{id}  extend the access (a later access_ends_at)

Every endpoint is administrator-only: 401 without a session, 403 for a member.
"""

import logging
import uuid
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Response, status
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.auth.dependencies import require_administrator
from app.auth.passwords import normalise_email
from app.config import Settings
from app.db import DbSession, utc_now
from app.errors import InvalidField, not_found, parse_resource_id
from app.invitations import service as invitations
from app.invitations.routes import (
    INVITATION_REFUSALS,
    NO_NUL,
    NO_STORE,
    CreatedInvitationOut,
    created_invitation_out,
    invitation_refusal,
)
from app.models import DataDeletionRequest, Invitation, Organisation, User
from app.organisations import overview
from app.runs.refusal import monthly_spend_eur
from app.settings_dependency import CurrentSettings

logger = logging.getLogger(__name__)

# Technical bounds only (PostgreSQL integer; date arithmetic stays in range), not product terms.
MAX_LIMIT = 2_147_483_647
MAX_ACCESS_PERIOD_DAYS = 36_500

# Serialises the creations of organisations, so that two cannot take the same name at once.
_ORGANISATION_NAMES_LOCK_KEY = 0x5157_4E30
NAME_TAKEN = "An organisation with this name already exists."

router = APIRouter(
    prefix="/admin/organisations",
    tags=["admin"],
    dependencies=[Depends(require_administrator)],
)

Limit = Annotated[int | None, Field(strict=True, ge=1, le=MAX_LIMIT)]


class OrganisationCreate(BaseModel):
    """Mirrors components/schemas/OrganisationCreate. A limit left empty means unlimited."""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=200, pattern=NO_NUL),
    ]
    seat_limit: Limit = None
    profile_quota: Limit = None
    access_period_days: Annotated[
        int | None, Field(strict=True, ge=1, le=MAX_ACCESS_PERIOD_DAYS)
    ] = None
    invitation_email: (
        Annotated[
            str,
            StringConstraints(strip_whitespace=True, min_length=1, max_length=320, pattern=NO_NUL),
        ]
        | None
    ) = None


class OrganisationAccessUpdate(BaseModel):
    """Mirrors components/schemas/OrganisationAccessUpdate."""

    model_config = ConfigDict(extra="forbid")

    access_ends_at: AwareDatetime


class OrganisationOut(BaseModel):
    """Mirrors components/schemas/Organisation."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    name: str
    status: Literal["pending_activation", "active", "acceptance_renewal_required"]
    seat_limit: int | None
    profile_quota: int | None
    access_period_days: int | None
    access_ends_at: datetime | None
    member_count: int
    created_at: datetime


class CreatedOrganisationOut(OrganisationOut):
    """Mirrors components/schemas/CreatedOrganisation."""

    invitation: CreatedInvitationOut | None


class AdminOrganisationOut(OrganisationOut):
    """Mirrors components/schemas/AdminOrganisation."""

    access_ended: bool
    profiles_used: int
    llm_cost_month_eur: str
    errors_7_days: int


class InvitationSummaryOut(BaseModel):
    """Mirrors components/schemas/InvitationSummary."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    email: str
    status: Literal["pending", "used", "revoked", "expired"]
    created_at: datetime
    expires_at: datetime


class OrganisationMemberOut(BaseModel):
    """Mirrors components/schemas/OrganisationMember."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    email: str
    role: Literal["admin", "member"]
    last_login_at: datetime | None


class DataDeletionSummaryOut(BaseModel):
    """Mirrors components/schemas/DataDeletionSummary."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["pending", "completed", "failed"]
    requested_at: datetime
    completed_at: datetime | None


class AdminOrganisationDetailOut(AdminOrganisationOut):
    """Mirrors components/schemas/AdminOrganisationDetail."""

    llm_cost_total_eur: str
    invitations: list[InvitationSummaryOut]
    members: list[OrganisationMemberOut]
    data_deletion: DataDeletionSummaryOut | None


class InstanceSummaryOut(BaseModel):
    """Mirrors components/schemas/InstanceSummary."""

    model_config = ConfigDict(extra="forbid")

    llm_cost_month_eur: str
    monthly_cap_eur: str | None
    runs_month: int
    insufficient_sources_month: int
    errors_7_days: int


class AdminOrganisationList(BaseModel):
    """Mirrors components/schemas/AdminOrganisationList."""

    model_config = ConfigDict(extra="forbid")

    organisations: list[AdminOrganisationOut]
    summary: InstanceSummaryOut


def _fields(organisation: Organisation, member_count: int) -> dict[str, Any]:
    return {
        "id": organisation.id,
        "name": organisation.name,
        "status": organisation.status,
        "seat_limit": organisation.seat_limit,
        "profile_quota": organisation.profile_quota,
        "access_period_days": organisation.access_period_days,
        "access_ends_at": organisation.access_ends_at,
        "member_count": member_count,
        "created_at": organisation.created_at,
    }


def _admin_fields(
    organisation: Organisation, counts: overview.Counts, now: datetime
) -> dict[str, Any]:
    ends = organisation.access_ends_at
    return _fields(organisation, counts.members) | {
        "access_ended": ends is not None and ends <= now,
        "profiles_used": counts.profiles_used,
        "llm_cost_month_eur": overview.money(counts.cost_month),
        "errors_7_days": counts.errors,
    }


def _name_taken(db: Session, name: str) -> bool:
    """Compared trimmed and without case. Holds a lock until the transaction ends."""
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _ORGANISATION_NAMES_LOCK_KEY})
    same = func.lower(func.trim(Organisation.name)) == func.lower(name)
    return db.scalar(select(Organisation.id).where(same).limit(1)) is not None


def initial_status(settings: Settings) -> str:
    # Self-hosted: activation is skipped (#42; owner decision, 27 Oct 2026).
    return "active" if settings.organisations_skip_activation else "pending_activation"


@router.post("", status_code=status.HTTP_201_CREATED, response_model=CreatedOrganisationOut)
def create_organisation(
    body: OrganisationCreate, response: Response, db: DbSession, settings: CurrentSettings
) -> CreatedOrganisationOut | JSONResponse:
    now = utc_now()
    email = None
    if body.invitation_email is not None:
        email = normalise_email(body.invitation_email)
        if not invitations.is_valid_email(email):
            raise InvalidField("invitation_email", "Invitation email is not valid.")
    if _name_taken(db, body.name):
        raise InvalidField("name", NAME_TAKEN)
    organisation_status = initial_status(settings)
    # The access period starts at activation: now on a self-hosted instance, later (#42) otherwise.
    access_ends_at = (
        now + timedelta(days=body.access_period_days)
        if organisation_status == "active" and body.access_period_days is not None
        else None
    )
    organisation = Organisation(
        name=body.name,
        status=organisation_status,
        seat_limit=body.seat_limit,
        profile_quota=body.profile_quota,
        access_period_days=body.access_period_days,
        access_ends_at=access_ends_at,
        created_at=now,
    )
    db.add(organisation)
    created = None
    if email is not None:
        db.flush()
        try:
            created = invitations.create_invitation(db, organisation, email, settings, now)
        except INVITATION_REFUSALS as error:
            db.rollback()
            return invitation_refusal(error)
    db.commit()
    logger.info("Organisation %s created (%s)", organisation.id, organisation_status)
    if created is not None:
        logger.info(
            "Invitation %s created for organisation %s", created.invitation.id, organisation.id
        )
        response.headers.update(NO_STORE)
    return CreatedOrganisationOut.model_validate(
        _fields(organisation, 0)
        | {"invitation": created_invitation_out(created) if created else None}
    )


@router.get("", response_model=AdminOrganisationList)
def list_organisations(db: DbSession, settings: CurrentSettings) -> AdminOrganisationList:
    now = utc_now()
    organisations = db.scalars(
        select(Organisation).order_by(Organisation.created_at, Organisation.id)
    ).all()
    counts = overview.organisation_counts(db, now)
    runs, insufficient = overview.runs_this_month(db, now)
    cap = settings.monthly_spend_cap_eur
    return AdminOrganisationList(
        organisations=[
            AdminOrganisationOut.model_validate(
                _admin_fields(organisation, counts.get(organisation.id, overview.Counts()), now)
            )
            for organisation in organisations
        ],
        summary=InstanceSummaryOut(
            llm_cost_month_eur=overview.money(monthly_spend_eur(db, now)),
            monthly_cap_eur=None if cap is None else overview.money(cap),
            runs_month=runs,
            insufficient_sources_month=insufficient,
            errors_7_days=sum(one.errors for one in counts.values()),
        ),
    )


@router.get("/{id}", response_model=AdminOrganisationDetailOut)
def get_organisation(id: str, response: Response, db: DbSession) -> AdminOrganisationDetailOut:
    organisation_id = parse_resource_id(id)
    organisation = db.scalar(select(Organisation).where(Organisation.id == organisation_id))
    if organisation is None:
        raise not_found()
    now = utc_now()
    counts = overview.organisation_counts(db, now, organisation.id)
    # Members: chosen columns only, so that no password hash is loaded here.
    invited = db.scalars(
        select(Invitation)
        .where(Invitation.organisation_id == organisation.id)
        .order_by(Invitation.created_at.desc(), Invitation.id)
    ).all()
    members = db.execute(
        select(User.id, User.email, User.role, User.last_login_at)
        .where(User.organisation_id == organisation.id)
        .order_by(User.created_at, User.id)
    ).all()
    deletion = db.scalar(
        select(DataDeletionRequest)
        .where(DataDeletionRequest.organisation_id == organisation.id)
        .order_by(DataDeletionRequest.requested_at.desc(), DataDeletionRequest.id.desc())
        .limit(1)
    )
    response.headers.update(NO_STORE)
    return AdminOrganisationDetailOut.model_validate(
        _admin_fields(organisation, counts.get(organisation.id, overview.Counts()), now)
        | {
            "llm_cost_total_eur": overview.money(overview.total_cost(db, organisation.id)),
            "invitations": [
                {
                    "id": row.id,
                    "email": row.email,
                    "status": invitations.invitation_status(row, now),
                    "created_at": row.created_at,
                    "expires_at": row.expires_at,
                }
                for row in invited
            ],
            "members": [dict(row._mapping) for row in members],
            "data_deletion": None
            if deletion is None
            else {
                "status": deletion.status,
                "requested_at": deletion.requested_at,
                "completed_at": deletion.completed_at,
            },
        }
    )


@router.patch("/{id}", response_model=OrganisationOut)
def extend_organisation_access(
    id: str, body: OrganisationAccessUpdate, db: DbSession
) -> OrganisationOut:
    organisation_id = parse_resource_id(id)
    organisation = db.scalar(
        select(Organisation).where(Organisation.id == organisation_id).with_for_update()
    )
    if organisation is None:
        raise not_found()

    new_end = body.access_ends_at
    if new_end <= utc_now():
        raise InvalidField("access_ends_at", "Access ends at must be in the future.")
    if organisation.access_ends_at is not None and new_end <= organisation.access_ends_at:
        raise InvalidField(
            "access_ends_at", "Access ends at must be later than the current end of access."
        )

    organisation.access_ends_at = new_end
    db.commit()
    logger.info("Access of organisation %s extended", organisation.id)
    return OrganisationOut.model_validate(
        _fields(organisation, invitations.count_members(db, organisation.id))
    )
