"""Person names of the suppression list (#46).

A name is stored as given, trimmed, with runs of spaces made one. Two names are the same entry
when they are equal ignoring case, accents and spacing: the comparison key folds the name with
the redaction engine's `fold`, the one the forced-name matching uses, so that "the same entry"
and "the same match" never disagree.
"""

from app.redaction.engine import fold


def clean_name(raw: str) -> str:
    """The stored form: trimmed, runs of white space made one space."""
    return " ".join(raw.split())


def name_key(name: str) -> str:
    """The comparison key: case- and accent-insensitive, spacing collapsed."""
    return fold(clean_name(name))[0]
