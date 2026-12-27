"""The year a source's web address carries: "Source dated 2022" (spec F4).

A brochure of 2022 still online reads like today's figures, because a fact shows the date the
source was fetched. Most sites file their documents by date, so the address often says how old a
document is. Read from the path only, never guessed from words of a file name.
"""

import re
from datetime import datetime
from typing import Final
from urllib.parse import urlsplit

_FIRST_YEAR: Final = 1995  # no page of the web is older
_SEGMENT: Final = re.compile(
    r"/((?:19|20)\d{2})(?=/)"  # /2022/ or /2022/08/
    r"|/((?:19|20)\d{2})(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])(?!\d)"  # /20220804-title
    r"|/((?:19|20)\d{2})-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])(?!\d)"  # /2022-08-04-title
)


def source_year(url: str | None, fetched_at: datetime | None) -> int | None:
    """The latest year in the address when it is earlier than the year of the fetch, else None."""
    if not url or fetched_at is None:
        return None
    try:
        path = urlsplit(url).path
    except ValueError:
        return None
    years = [int(a or b or c) for a, b, c in _SEGMENT.findall(path)]
    latest = max((year for year in years if _FIRST_YEAR <= year <= fetched_at.year), default=None)
    return latest if latest is not None and latest < fetched_at.year else None
