"""Domains in the one form the crawler matches (#46).

A `domain` entry is stored, and a crawled host is compared, in the same form: lower case, no
trailing dot, an internationalised name in its ASCII (IDNA) form. An entry also drops scheme,
user, path, query, port and a leading `www.`, so `https://WWW.Bücher.example/x` and
`xn--bcher-kva.example` are the same entry. Standard library only (the `idna` codec).
"""

import re
from typing import Final
from urllib.parse import urlsplit

MAX_DOMAIN_LENGTH: Final = 253  # DNS limit, below the 300 characters of the column
_LABEL: Final = re.compile(r"(?!-)[a-z0-9-]{1,63}(?<!-)")


class MalformedDomain(ValueError):
    """The value is not a domain name. The message never carries the value."""

    def __init__(self) -> None:
        super().__init__("not a valid domain")


def ascii_domain(host: str) -> str:
    """A host in lower case, without trailing dot, in its ASCII (IDNA) form. A host that cannot
    be converted is returned lower-cased (it then matches no entry, which are all ASCII)."""
    host = host.strip().lower().rstrip(".")
    if host.isascii():
        return host
    try:
        return host.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return host


def normalise_domain(raw: str) -> str:
    """The stored form of a `domain` entry. Raises MalformedDomain for anything else."""
    text = raw.strip()
    if not text or any(char.isspace() for char in text):
        raise MalformedDomain
    try:
        parts = urlsplit(text if "//" in text else "//" + text)
        host = parts.hostname
        parts.port  # noqa: B018 - a port that is not a number raises ValueError
    except ValueError:
        raise MalformedDomain from None
    if not host:
        raise MalformedDomain
    host = host.rstrip(".")
    if not host.isascii():
        try:
            host = host.encode("idna").decode("ascii").lower()
        except UnicodeError:
            raise MalformedDomain from None
    labels = host.split(".")
    if (
        len(labels) < 2
        or len(host) > MAX_DOMAIN_LENGTH
        or not all(_LABEL.fullmatch(label) for label in labels)
        or labels[-1].isdigit()
    ):
        raise MalformedDomain
    if labels[0] == "www" and len(labels) > 2:
        labels = labels[1:]
    return ".".join(labels)
