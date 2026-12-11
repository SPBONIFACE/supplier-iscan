"""The one way to protect an endpoint: depend on `require_session`.

    @router.get("/things")
    def list_things(principal: CurrentPrincipal) -> ...:

It answers 401 when the session cookie is missing, unknown (tampered), expired or revoked. Tests of
every protected endpoint call `tests.auth_support.assert_requires_session`.

Administrator-only endpoints depend on `AdministratorPrincipal` instead (or put
`require_administrator` in the router's dependencies): 401 without a valid session, then 403 for a
signed-in member.

`CurrentPrincipal` (and so the organisation scope) also refuses, in this order (#41):

1. on a hosted instance, a member whose organisation is not active, with 403
   `organisation_not_activated` (`pending_activation`) or `organisation_acceptance_renewal_required`
   (`acceptance_renewal_required`) (`app.activation.state`);
2. a member who has not accepted the account-use rules that apply to them, with 403
   `account_rules_not_accepted` (`app.acceptances.rules`): the rules come only after activation.

The few endpoints a member must reach before that depend on `SessionPrincipal`, which checks the
session only (`GET /auth/me`, `POST /auth/logout`, the activation endpoints), or on
`ActivatedPrincipal`, which also checks that the organisation is active but not the rules
(`POST /me/acceptances`). Administrators are never refused for either reason.
"""

import uuid
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status

from app.acceptances.rules import (
    ACCOUNT_RULES_NOT_ACCEPTED,
    ACCOUNT_RULES_NOT_ACCEPTED_REASON,
    account_rules_acceptance_required,
)
from app.activation.state import REFUSALS, organisation_acceptance_required
from app.auth.sessions import SESSION_COOKIE_NAME, find_active_session
from app.db import DbSession, utc_now
from app.errors import RunRefusedError
from app.settings_dependency import CurrentSettings

AUTHENTICATION_REQUIRED = "Authentication required."
ADMINISTRATOR_REQUIRED = "Administrator access required."


@dataclass(frozen=True)
class Principal:
    """The signed-in user of the current request."""

    user_id: uuid.UUID
    email: str
    role: str
    organisation_id: uuid.UUID
    session_id: uuid.UUID


def _unauthorised() -> HTTPException:
    return HTTPException(status.HTTP_401_UNAUTHORIZED, detail=AUTHENTICATION_REQUIRED)


def session_token(request: Request) -> str:
    """The session cookie, checked before any database access."""
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        raise _unauthorised()
    return token


def require_session(token: Annotated[str, Depends(session_token)], db: DbSession) -> Principal:
    found = find_active_session(db, token, utc_now())
    if found is None:
        raise _unauthorised()
    user_session, user = found
    return Principal(
        user_id=user.id,
        email=user.email,
        role=user.role,
        organisation_id=user.organisation_id,
        session_id=user_session.id,
    )


# The signed-in user, session check only (401 when there is none). Only for the endpoints a member
# reaches before activation or before accepting the account-use rules; every other endpoint uses
# `CurrentPrincipal`.
SessionPrincipal = Annotated[Principal, Depends(require_session)]


def require_active_organisation(
    principal: SessionPrincipal, db: DbSession, settings: CurrentSettings
) -> Principal:
    """The session, then 403 when the member's organisation must be activated or renew first."""
    required = organisation_acceptance_required(
        db, principal.organisation_id, principal.role, settings
    )
    if required is not None:
        reason, detail = REFUSALS[required]
        raise RunRefusedError(reason, detail)
    return principal


# The signed-in user of an active organisation (401, then 403 `organisation_not_activated` or
# `organisation_acceptance_renewal_required`), whether or not they accepted the account-use rules.
# Only for `POST /me/acceptances`.
ActivatedPrincipal = Annotated[Principal, Depends(require_active_organisation)]


def require_member_session(principal: ActivatedPrincipal, db: DbSession) -> Principal:
    """The session and an active organisation, then 403 `account_rules_not_accepted` for a member
    who must accept the account-use rules first."""
    if account_rules_acceptance_required(db, principal.user_id, principal.role):
        raise RunRefusedError(ACCOUNT_RULES_NOT_ACCEPTED_REASON, ACCOUNT_RULES_NOT_ACCEPTED)
    return principal


# Type of an endpoint parameter that receives the signed-in user (401 when there is none; 403 for a
# member of an organisation that is not active, then for one who has not accepted the current
# account-use rules).
CurrentPrincipal = Annotated[Principal, Depends(require_member_session)]


def require_administrator(principal: SessionPrincipal) -> Principal:
    if principal.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=ADMINISTRATOR_REQUIRED)
    return principal


# Type of an endpoint parameter that receives a signed-in administrator (401, then 403).
AdministratorPrincipal = Annotated[Principal, Depends(require_administrator)]
