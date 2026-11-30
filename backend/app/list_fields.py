"""List fields of the profile definition (spec F3, #230).

A `fact` field declared `list` holds one ordinary fact per entry, at most `LIST_MAX_ENTRIES`, with
no change to the database: entry 1 is stored under the field id itself, entry n (n >= 2) under
`<field id>#<n>`. A definition id matches `^[a-z][a-z0-9_]{0,59}$`, so it never contains `#` and
never collides with an entry key; entry 1 keeps the plain id, so every check that looks for the
field's own row keeps working. Entries are always ordered by n as a number (`#2` before `#10`),
never by the text of the key.

Two values with the same site key are the same site: the first one kept stays, with its quote and
source. The extraction stage (both concurrency paths), the targeted search for empty fields, the
routes, the assessment and the evaluation harness all use this module, never a copy of it.
"""

import re
from collections.abc import Callable, Iterable
from enum import StrEnum
from typing import Final

from app.extraction.grounding import fold

LIST_MAX_ENTRIES: Final = 12
SEPARATOR: Final = "#"

# The first comma or opening bracket ends the part of a value that names the site.
_SITE_END = re.compile(r"[,(\[{（【]")
_NOT_WORD = re.compile(r"[\W_]+")


class Merged(StrEnum):
    """What `add_entry` did with a value."""

    KEPT = "kept"
    DUPLICATE = "duplicate"
    OVER_CAP = "over_cap"


def entry_key(field_id: str, n: int) -> str:
    """The stored key of entry `n` (1-based) of a field: the field id for entry 1."""
    if n < 1:
        raise ValueError("entries are numbered from 1")
    return field_id if n == 1 else f"{field_id}{SEPARATOR}{n}"


def base_field(key: str) -> str:
    """The field id of a stored key: `production_sites#2` gives `production_sites`."""
    return key.split(SEPARATOR, 1)[0]


def entry_number(key: str) -> int:
    """The entry number of a stored key: 1 for the plain field id, n for `<id>#<n>`."""
    _base, found, number = key.partition(SEPARATOR)
    if not found:
        return 1
    try:
        return max(int(number), 1)
    except ValueError:
        return 1


def site_key(value: str) -> str:
    """The value with case, accents and punctuation ignored, cut at the first comma or opening
    bracket, spaces collapsed: "Newnan, Georgia (USA)" and "newnan" give "newnan"."""
    head = _SITE_END.split(fold(value), maxsplit=1)[0]
    return " ".join(_NOT_WORD.sub(" ", head).split())


def add_entry[T](
    entries: list[T], candidate: T, value_of: Callable[[T], str], cap: int = LIST_MAX_ENTRIES
) -> Merged:
    """Merge one kept value into the entries of a list field, in canonical order: a value with the
    site key of an entry already kept is dropped (the first keeps its value, quote and source);
    beyond `cap` entries nothing is stored."""
    key = site_key(value_of(candidate))
    if any(site_key(value_of(entry)) == key for entry in entries):
        return Merged.DUPLICATE
    if len(entries) >= cap:
        return Merged.OVER_CAP
    entries.append(candidate)
    return Merged.KEPT


def grouped[T](rows: Iterable[T], key_of: Callable[[T], str]) -> dict[str, list[T]]:
    """Stored rows by field id, each field's entries ordered by entry number."""
    groups: dict[str, list[T]] = {}
    for row in rows:
        groups.setdefault(base_field(key_of(row)), []).append(row)
    for entries in groups.values():
        entries.sort(key=lambda row: entry_number(key_of(row)))
    return groups
