"""Whether a member must accept the account-use rules (#41; spec F7, Flow 2 step 3).

- While no `account_rules` version is published, there is nothing to accept: nobody is refused
  (an instance that has not published its rules yet keeps working).
- Otherwise a member must have accepted an `account_rules` version V such that no version flagged
  `material` was published after V in V's language. A newer version not flagged `material` asks
  for nothing; a newer `material` one asks again. The first version always has to be accepted.
- Administrators are never asked (owner decision, 27 Oct 2026); every member is, the
  representative included.

One query per request, on indexed columns.
"""

import uuid

from sqlalchemy import and_, any_, exists, select
from sqlalchemy.orm import Session, aliased

from app.models import Acceptance, DocumentVersion
from app.models.documents import ACCOUNT_RULES

ACCOUNT_RULES_NOT_ACCEPTED_REASON = "account_rules_not_accepted"
ACCOUNT_RULES_NOT_ACCEPTED = "Accept the account-use rules to continue."


def account_rules_acceptance_required(db: Session, user_id: uuid.UUID, role: str) -> bool:
    if role == "admin":
        return False
    accepted = aliased(DocumentVersion)
    later = aliased(DocumentVersion)
    superseded = exists().where(
        later.kind == ACCOUNT_RULES,
        later.material.is_(True),
        later.language == accepted.language,
        later.published_at > accepted.published_at,
    )
    still_valid = exists(
        select(Acceptance.id)
        .join(accepted, accepted.id == any_(Acceptance.document_version_ids))
        .where(
            Acceptance.user_id == user_id,
            Acceptance.kind == ACCOUNT_RULES,
            accepted.kind == ACCOUNT_RULES,
            ~superseded,
        )
    )
    published = exists().where(DocumentVersion.kind == ACCOUNT_RULES)
    return bool(db.scalar(select(and_(published, ~still_valid))))


def account_rules_accepted_before(db: Session, user_id: uuid.UUID) -> bool:
    """True when the user has accepted some version of the account-use rules: when they must
    accept again, the screen says that a new version replaces the one accepted earlier."""
    accepted = exists().where(Acceptance.user_id == user_id, Acceptance.kind == ACCOUNT_RULES)
    return bool(db.scalar(select(accepted)))
