"""Whether a member's organisation must be activated, or must accept its documents again (#41).

- Hosted instance only. On a self-hosted instance organisations are active from creation (#9;
  owner decision, 27 Oct 2026) and nobody is ever refused for this reason, whatever the stored
  status.
- Administrators are never refused for this reason (they run the instance; they are not members of
  the client organisations).
- `pending_activation` asks for the activation, `acceptance_renewal_required` for the renewal;
  `active` for nothing.

This check comes before the account-use rules (`app.acceptances.rules`): the rules screen comes
only after activation. One indexed query per request (the organisation's primary key).
"""

import uuid
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Organisation

OrganisationAcceptance = Literal["activation", "renewal"]

PENDING = "pending_activation"
ACTIVE = "active"
RENEWAL_REQUIRED = "acceptance_renewal_required"

ORGANISATION_NOT_ACTIVATED_REASON = "organisation_not_activated"
ORGANISATION_NOT_ACTIVATED = (
    "Your organisation is not activated yet. Complete the activation to continue."
)
RENEWAL_REQUIRED_REASON = "organisation_acceptance_renewal_required"
RENEWAL_REQUIRED_MESSAGE = (
    "Your organisation must accept the new version of its documents to continue."
)

# The 403 (reason, detail) for each required acceptance.
REFUSALS: dict[OrganisationAcceptance, tuple[str, str]] = {
    "activation": (ORGANISATION_NOT_ACTIVATED_REASON, ORGANISATION_NOT_ACTIVATED),
    "renewal": (RENEWAL_REQUIRED_REASON, RENEWAL_REQUIRED_MESSAGE),
}
_BY_STATUS: dict[str, OrganisationAcceptance] = {
    PENDING: "activation",
    RENEWAL_REQUIRED: "renewal",
}


def organisation_acceptance_required(
    db: Session, organisation_id: uuid.UUID, role: str, settings: Settings
) -> OrganisationAcceptance | None:
    if role == "admin" or settings.organisations_skip_activation:
        return None
    status = db.scalar(select(Organisation.status).where(Organisation.id == organisation_id))
    return _BY_STATUS.get(status or "")
