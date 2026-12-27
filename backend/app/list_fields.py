"""List fields of the profile definition (spec F3, #230).

A `fact` field declared `list` holds one ordinary fact per entry, at most `LIST_MAX_ENTRIES`, with
no change to the database: entry 1 is stored under the field id itself, entry n (n >= 2) under
`<field id>#<n>`. A definition id matches `^[a-z][a-z0-9_]{0,59}$`, so it never contains `#` and
never collides with an entry key; entry 1 keeps the plain id, so every check that looks for the
field's own row keeps working. Entries are always ordered by n as a number (`#2` before `#10`),
never by the text of the key.

Two values with the same site key are the same site: the first one kept stays, with its quote and
source. Two values giving the same total ("31 production sites", "31 plants in 26 countries") are
also one entry: the first one that gives the number of countries stays. The extraction stage (both
concurrency paths), the targeted search for empty fields, the routes, the assessment and the
evaluation harness all use this module, never a copy of it.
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


# A value that only counts the sites, on folded text: "31 production sites in 26 countries". What
# follows the noun must be nothing, a spread or punctuation, so "3 plants in Lyon" is a place.
_TOTAL = re.compile(
    r"(?P<about>(?:over|more than|about|around|some|plus de|environ) )?(?P<count>\d+) "
    r"(?:(?:production|manufacturing|industrial) )?"
    r"(?:sites?|plants?|factory|factories|facilities|usines?)"
    r"(?: (?:de production|de fabrication|industriels?))?"
    r"(?=$|[,;(]| (?:worldwide|globally|around the world|dans le monde)\b"
    r"| (?:in|dans) \d+ (?:countries|pays)\b)"
)
_COUNTRIES = re.compile(r"\b(?:in|dans) (\d+) (?:countries|pays)\b")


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


def _total(value: str) -> tuple[bool, str, str | None] | None:
    """What a value that only counts the sites says: approximate or not, the count, and the
    number of countries when given. None for any other value."""
    text = " ".join(fold(value).split())
    found = _TOTAL.match(text)
    if found is None:
        return None
    countries = _COUNTRIES.search(text)
    return bool(found["about"]), found["count"], countries[1] if countries else None


def _same_site(first: str, second: str) -> bool:
    a, b = _total(first), _total(second)
    if a is not None and b is not None:
        return a[:2] == b[:2] and (a[2] == b[2] or None in (a[2], b[2]))
    return site_key(first) == site_key(second)


def _adds_countries(entry: str, candidate: str) -> bool:
    a, b = _total(entry), _total(candidate)
    return a is not None and b is not None and a[2] is None and b[2] is not None


def add_entry[T](
    entries: list[T], candidate: T, value_of: Callable[[T], str], cap: int = LIST_MAX_ENTRIES
) -> Merged:
    """Merge one kept value into the entries of a list field, in canonical order: a value with the
    site key of an entry already kept is dropped (the first keeps its value, quote and source),
    except that a total giving the number of countries takes the place of the same total without
    it; beyond `cap` entries nothing is stored."""
    value = value_of(candidate)
    for position, entry in enumerate(entries):
        if _same_site(value_of(entry), value):
            if _adds_countries(value_of(entry), value):
                entries[position] = candidate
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
