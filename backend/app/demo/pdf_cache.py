"""The anonymous demo card PDF must not be able to exhaust memory (#50, QA).

A render takes seconds and a lot of memory, and anyone may ask for it. So:
- a rendered file is kept in memory per demo profile, language and content version, and reused.
  The key holds the profile's id, drawn anew whenever `python -m app.demo load` replaces the set,
  and a hash of the profile's stored content (`content_version`), which changes whenever a row is
  edited in place (the suppression job, #46, in the worker process). So a stale file is never
  served, whichever process changed the row; the cache is also bounded (least recently used goes
  first, so superseded versions age out) and is cleared by the command when it runs in the same
  process;
- at most `MAX_RENDERS` files are rendered at once in this process; a request that cannot get a
  place within `WAIT_SECONDS` is told to retry, with a plain 503 and `Retry-After`.
"""

import hashlib
import json
import threading
import uuid
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

MAX_CACHED = 64
MAX_RENDERS = 2
WAIT_SECONDS = 5.0
RETRY_AFTER_SECONDS = 10

BUSY = "Many PDFs are being prepared right now. Please try again in a few seconds."

Key = tuple[uuid.UUID, str, str]

_lock = threading.Lock()
_cache: OrderedDict[Key, bytes] = OrderedDict()
_slots = threading.BoundedSemaphore(MAX_RENDERS)


class Busy(Exception):
    """No render place became free in time."""


def clear() -> None:
    with _lock:
        _cache.clear()


def content_version(*parts: Any) -> str:
    """A short hash of the stored content of a demo profile (its JSON columns and name)."""
    encoded = json.dumps(parts, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:32]


def _get(key: Key) -> bytes | None:
    with _lock:
        found = _cache.get(key)
        if found is not None:
            _cache.move_to_end(key)
        return found


def _put(key: Key, content: bytes) -> None:
    with _lock:
        _cache[key] = content
        _cache.move_to_end(key)
        while len(_cache) > MAX_CACHED:
            _cache.popitem(last=False)


def cached_pdf(
    profile_id: uuid.UUID,
    lang: str,
    render: Callable[[], bytes],
    wait: float | None = None,
    version: str = "",
) -> bytes:
    """The file for this profile, language and content version: from the cache, else rendered
    (at most `MAX_RENDERS` at once). Raises Busy when no place is free within the wait."""
    key = (profile_id, lang, version)
    found = _get(key)
    if found is not None:
        return found
    if not _slots.acquire(timeout=WAIT_SECONDS if wait is None else wait):
        raise Busy
    try:
        found = _get(key)  # another request may have just made it
        if found is None:
            found = render()
            _put(key, found)
        return found
    finally:
        _slots.release()
