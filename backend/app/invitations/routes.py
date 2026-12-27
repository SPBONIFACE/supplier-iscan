"""Invitation endpoints (openapi.yaml, tags `admin` and `invitations`; spec Flow 2, F7).

Administrator only (401 without a session, 403 for a member):

    POST   /admin/organisations/{id}/invitations   create; returns the link once
    DELETE /admin/invitations/{id}                 revoke an unused invitation

Public, the token being the credential:

    POST /invitations/check    validity check (changes no state)
    POST /invitations/accept   set a password, join the organisation, get signed in

The token travels in the JSON body, never in a URL (the link carries it in the fragment).
"""

import logging
import uuid
from collections.abc import Callable, Coroutine
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy import select
from sqlalchemy.exc import InterfaceError, OperationalError

from app.auth.access import PUBLIC
from app.auth.dependencies import require_administrator
from app.auth.passwords import normalise_email
from app.auth.routes import CurrentUser, current_user
from app.auth.sessions import set_session_cookie
from app.db import DatabaseUnavailable, DbSession, utc_now
from app.errors import (
    InvalidField,
    _on_database_unavailable,
    _on_invalid_field,
    _on_validation_error,
    not_found,
    parse_resource_id,
)
from app.invitations import service
from app.models import Invitation, Organisation
from app.settings_dependency import CurrentSettings

logger = logging.getLogger(__name__)

admin_router = APIRouter(
    prefix="/admin", tags=["admin"], dependencies=[Depends(require_administrator)]
)
NO_STORE = {"Cache-Control": "no-store"}
# PostgreSQL text holds no NUL character: refused as a 422 on the field, not a failed insert.
NO_NUL = r"^[^\x00]*$"


class NoStoreRoute(APIRoute):
    """Answers of the public endpoints are never cached, a 422 from the body check and a 503
    for an unavailable database included."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def no_store(request: Request) -> Response:
            try:
                response = await handler(request)
            except RequestValidationError as error:
                response = await _on_validation_error(request, error)
            except InvalidField as error:
                response = await _on_invalid_field(request, error)
            except (DatabaseUnavailable, OperationalError, InterfaceError) as error:
                response = await _on_database_unavailable(request, error)
            response.headers.update(NO_STORE)
            return response

        return no_store


public_router = APIRouter(
    prefix="/invitations",
    tags=["invitations"],
    dependencies=[PUBLIC],
    route_class=NoStoreRoute,
)


class InvitationCreate(BaseModel):
    """Mirrors components/schemas/InvitationCreate."""

    model_config = ConfigDict(extra="forbid")

    email: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=3, max_length=320, pattern=NO_NUL),
    ]


class CreatedInvitationOut(BaseModel):
    """Mirrors components/schemas/CreatedInvitation."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    organisation_id: uuid.UUID
    email: str
    expires_at: datetime
    link: str


def created_invitation_out(created: service.CreatedInvitation) -> CreatedInvitationOut:
    invitation = created.invitation
    return CreatedInvitationOut(
        id=invitation.id,
        organisation_id=invitation.organisation_id,
        email=invitation.email,
        expires_at=invitation.expires_at,
        link=created.link,
    )


# Why an invitation is refused (components/schemas/InvitationRefusal).
_REFUSALS: dict[type[Exception], tuple[str, str]] = {
    service.EmailHasAccount: ("email_has_account", service.EMAIL_HAS_ACCOUNT),
    service.SeatLimitReached: ("seat_limit_reached", service.SEAT_LIMIT_REACHED),
    service.InvitationPending: ("invitation_pending", service.INVITATION_PENDING),
}
INVITATION_REFUSALS = tuple(_REFUSALS)


def invitation_refusal(error: Exception) -> JSONResponse:
    reason, detail = _REFUSALS[type(error)]
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT, content={"detail": detail, "reason": reason}
    )


class InvitationCheck(BaseModel):
    """Mirrors components/schemas/InvitationCheck."""

    model_config = ConfigDict(extra="forbid")

    email: str
    organisation_name: str
    expires_at: datetime


class InvitationToken(BaseModel):
    """Mirrors components/schemas/InvitationToken.

    No length bound here: an empty or oversized token is a malformed token and answers the same
    404 as an unknown one, not a 422 (the service refuses it).
    """

    model_config = ConfigDict(extra="forbid")

    token: str


class InvitationAccept(InvitationToken):
    """Mirrors components/schemas/InvitationAccept. The minimum length is configured."""

    # Not stripped: spaces are valid in a password.
    password: Annotated[str, StringConstraints(min_length=1, max_length=1024)]


def _refused() -> HTTPException:
    return HTTPException(
        status.HTTP_404_NOT_FOUND, detail=service.INVALID_INVITATION, headers=NO_STORE
    )


@admin_router.post(
    "/organisations/{id}/invitations",
    status_code=status.HTTP_201_CREATED,
    response_model=CreatedInvitationOut,
)
def create_invitation(
    id: str,
    body: InvitationCreate,
    response: Response,
    db: DbSession,
    settings: CurrentSettings,
) -> CreatedInvitationOut | JSONResponse:
    organisation_id = parse_resource_id(id)
    # Locked: a double submit creates one invitation, and the second is told it is pending.
    organisation = db.scalar(
        select(Organisation).where(Organisation.id == organisation_id).with_for_update()
    )
    if organisation is None:
        raise not_found()
    email = normalise_email(body.email)
    if not service.is_valid_email(email):
        raise InvalidField("email", "Email is not valid.")
    try:
        created = service.create_invitation(db, organisation, email, settings, utc_now())
    except INVITATION_REFUSALS as error:
        return invitation_refusal(error)
    db.commit()
    logger.info("Invitation %s created for organisation %s", created.invitation.id, organisation.id)
    response.headers.update(NO_STORE)
    return created_invitation_out(created)


@admin_router.delete(
    "/invitations/{id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response
)
def revoke_invitation(id: str, db: DbSession) -> Response:
    invitation_id = parse_resource_id(id)
    invitation = db.scalar(
        select(Invitation).where(Invitation.id == invitation_id).with_for_update()
    )
    if invitation is None:
        raise not_found()
    try:
        service.revoke_invitation(invitation, utc_now())
    except service.InvitationAlreadyUsed:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=service.ALREADY_USED) from None
    db.commit()
    logger.info("Invitation %s revoked", invitation.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@public_router.post("/check", response_model=InvitationCheck)
def check_invitation(body: InvitationToken, db: DbSession) -> InvitationCheck:
    try:
        invitation, organisation = service.check_invitation(db, body.token, utc_now())
    except service.InvitationRefused:
        raise _refused() from None
    return InvitationCheck(
        email=invitation.email,
        organisation_name=organisation.name,
        expires_at=invitation.expires_at,
    )


@public_router.post("/accept", response_model=CurrentUser)
def accept_invitation(
    body: InvitationAccept,
    response: Response,
    db: DbSession,
    settings: CurrentSettings,
) -> CurrentUser:
    minimum = settings.password_min_length
    if len(body.password) < minimum:
        raise InvalidField("password", f"Password must be at least {minimum} characters.")
    try:
        accepted = service.accept_invitation(db, body.token, body.password, utc_now())
    except service.InvitationRefused:
        raise _refused() from None
    except service.SeatLimitReached:
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail=service.SEAT_LIMIT_REACHED, headers=NO_STORE
        ) from None
    db.commit()
    user = accepted.user
    logger.info(
        "Invitation accepted: user %s joined organisation %s", user.id, user.organisation_id
    )

    set_session_cookie(response, accepted.session_token)
    return current_user(db, settings, user.id, user.email, user.role, user.organisation_id)
