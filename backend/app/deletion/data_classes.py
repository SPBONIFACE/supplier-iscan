"""The Data-class list of #43: what a deletion removes, and what it keeps on purpose.

Both deletion functions (`app.deletion.service`) and the completeness scan of the tests read this
list, so that a data class added later (`SupplierDocument`, the return archive) is deleted and
checked by adding it here. `tests/deletion/test_data_classes.py` fails for a table that is in
neither `DATA_CLASSES` nor `KEPT_TABLES`.

- `RUN_CONTENT`: rows of a profile run, deleted with the profile. Each table has a trigger that
  refuses a new row for a deleted run (#43 migration); a new table here needs one too.
- `IDENTITY_DATA`: the supplier identity record and the identity chats that led to it, deleted with
  the last profile that uses the record; all of the organisation's for an organisation-wide
  deletion, unconfirmed chats included.
- The run row itself (`profile_runs`) is kept as a deleted record (`deleted_at` set, no identity
  link), so that the quota and the cost records stay.
"""

from dataclasses import dataclass, field
from typing import Any

from app.models import (
    AssessmentItem,
    BuyerInput,
    CrawlPermission,
    Fact,
    IdentitySession,
    RunFailure,
    Source,
    SupplierIdentity,
)


@dataclass(frozen=True)
class DataClass:
    """One data class: its key in the counts, its model, and the column that links a row to what
    is deleted (the run id for run content, the identity id for identity data)."""

    key: str
    model: Any
    link: Any


# In deletion order: sources last, since facts and linked sources point to them.
RUN_CONTENT: tuple[DataClass, ...] = (
    DataClass("buyer_inputs", BuyerInput, BuyerInput.run_id),
    DataClass("assessment_statements", AssessmentItem, AssessmentItem.run_id),
    DataClass("facts", Fact, Fact.run_id),
    DataClass("run_failures", RunFailure, RunFailure.run_id),
    DataClass("crawl_permissions", CrawlPermission, CrawlPermission.run_id),
    DataClass("sources", Source, Source.run_id),
)
# In deletion order: the chats point to the record.
IDENTITY_DATA: tuple[DataClass, ...] = (
    DataClass("identity_sessions", IdentitySession, IdentitySession.identity_id),
    DataClass("supplier_identities", SupplierIdentity, SupplierIdentity.id),
)
DATA_CLASSES: tuple[DataClass, ...] = RUN_CONTENT + IDENTITY_DATA

# Kept by both deletions, each for a stated reason (issue #43, Data-class list).
KEPT_TABLES: dict[str, str] = {
    "profile_runs": "kept as a deleted record: quota and cost records",
    "jobs": "ids only; a queued job for a deleted run does nothing",
    "llm_usage": "tokens and cost, never text; keeps the run id",
    "usage_events": "user, organisation, kind, time",
    "organisations": "account",
    "users": "account",
    "sessions": "account",
    "invitations": "account",
    "acceptances": "create-only record of the organisation's own acceptance",
    "document_versions": "published documents, global",
    "document_contents": "published documents, global",
    "crawl_slots": "rate limit per hashed domain; no supplier name, no organisation",
    "suppression_entries": "operator list, global",
    "demo_profiles": "stripped copies, no link to any organisation",
    "provider_configs": "configuration",
    "provider_settings": "the administrator's choice per role and its change record; ids only",
    "data_deletion_requests": "the record of the deletion; no supplier content",
}

PROFILES = "profiles"
COUNT_KEYS: tuple[str, ...] = (PROFILES, *(data_class.key for data_class in DATA_CLASSES))
# The counts the API shows (components/schemas/DataDeletionCounts), from the counts above.
PUBLIC_COUNTS: dict[str, str] = {
    "profiles": PROFILES,
    "source_documents": "sources",
    "facts": "facts",
    "assessment_statements": "assessment_statements",
    "buyer_inputs": "buyer_inputs",
    "identity_chats": "identity_sessions",
}


@dataclass
class Counts:
    """Rows per data class, and the profiles (runs turned into deleted records)."""

    values: dict[str, int] = field(default_factory=lambda: dict.fromkeys(COUNT_KEYS, 0))

    def __getitem__(self, key: str) -> int:
        return self.values[key]

    def add(self, key: str, count: int) -> None:
        self.values[key] += count

    def merge(self, other: "Counts") -> None:
        for key, count in other.values.items():
            self.values[key] = self.values.get(key, 0) + count

    def as_dict(self) -> dict[str, int]:
        return dict(self.values)

    @classmethod
    def from_dict(cls, stored: dict[str, Any] | None) -> "Counts":
        counts = cls()
        for key, value in (stored or {}).items():
            if key in counts.values and isinstance(value, int):
                counts.values[key] = value
        return counts

    def public(self) -> dict[str, int]:
        return {name: self.values[key] for name, key in PUBLIC_COUNTS.items()}

    def summary(self) -> str:
        """For a log line: keys and numbers only."""
        return ", ".join(f"{key}={count}" for key, count in self.values.items())
