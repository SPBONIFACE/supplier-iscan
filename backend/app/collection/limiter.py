"""The per-domain rate limit of the crawler, shared by every worker process (#96).

One request at a time per domain, and a minimum delay after each one, whichever process sends it.
The state is one row per domain in PostgreSQL (`crawl_slots`), so any number of workers share it:

- A slot is a lease on the row. It is taken in one short transaction and given back in another, so
  no transaction or connection stays open during the request.
- Every time comes from the database's clock (`clock_timestamp()`), never from a worker's.
- The lease outlasts the longest request it covers. If a worker dies while holding a slot, the
  others wait for the lease to end, then go on.
- If the database does not answer, taking a slot raises and the request is not sent: the run pauses
  ("The database is unavailable.") and never crawls without the limit.

The slot is attached to the guarded client, so it covers every request of a collection: robots.txt,
tdmrep.json, sitemaps, pages, PDFs, retries and each redirect hop.
"""

import hashlib
import logging
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.db import Database

logger = logging.getLogger(__name__)

# Added to the longest duration of the request: covers a slow commit or a paused process.
LEASE_MARGIN_SECONDS = 30.0
# The longest sleep before looking again: bounds how late a freed slot, or a stop, is noticed.
POLL_SECONDS = 0.5
# Rows unused for this long are removed when a collection starts.
KEEP_SECONDS = 3600.0

# One statement, so that two workers can never both take the slot: the second one waits for the
# row lock of the first, then finds the condition false.
_TAKE = text("""
    INSERT INTO crawl_slots AS slot (domain_hash, holder, lease_expires_at, next_request_at)
    VALUES (:key, :holder, clock_timestamp() + make_interval(secs => :lease), clock_timestamp())
    ON CONFLICT (domain_hash) DO UPDATE
    SET holder = excluded.holder,
        lease_expires_at = clock_timestamp() + make_interval(secs => :lease)
    WHERE (slot.holder IS NULL OR slot.lease_expires_at <= clock_timestamp())
      AND slot.next_request_at <= clock_timestamp()
    RETURNING 1
""")
_REMAINING_DELAY = text("""
    SELECT CASE WHEN holder IS NULL
           THEN EXTRACT(EPOCH FROM next_request_at - clock_timestamp())::float END
    FROM crawl_slots WHERE domain_hash = :key
""")
_GIVE_BACK = text("""
    UPDATE crawl_slots
    SET holder = NULL, next_request_at = clock_timestamp() + make_interval(secs => :delay)
    WHERE domain_hash = :key AND holder = :holder
""")
_REMOVE_OLD = text("""
    DELETE FROM crawl_slots WHERE domain_hash IN (
        SELECT domain_hash FROM crawl_slots
        WHERE greatest(next_request_at, lease_expires_at)
              < clock_timestamp() - make_interval(secs => :keep)
        FOR UPDATE SKIP LOCKED
    )
""")


def slot_key(host: str) -> str:
    """The row key of a host. `www.` is the same website. Hashed: the table outlives the profiles
    of a run, so it must not say which suppliers were looked at."""
    name = host.lower().rstrip(".").removeprefix("www.")
    return hashlib.sha256(name.encode()).hexdigest()


class DomainRateLimiter:
    def __init__(
        self,
        database: Database,
        min_delay_seconds: float,
        check_stop: Callable[[], None] = lambda: None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """`check_stop` is called during a wait: it raises when a member stopped the run, and
        extends the lease of the job."""
        self._database = database
        self._delay = min_delay_seconds
        self._check_stop = check_stop
        self._sleep = sleep
        with database.engine.begin() as connection:
            connection.execute(_REMOVE_OLD, {"keep": KEEP_SECONDS})

    @contextmanager
    def slot(self, host: str, longest_seconds: float) -> Iterator[None]:
        """Hold the slot of `host` for one request that lasts at most `longest_seconds`."""
        key, holder = slot_key(host), uuid.uuid4()
        # The delay is part of the lease: it also holds after a worker that died.
        lease = longest_seconds + LEASE_MARGIN_SECONDS + self._delay
        while (wait := self._take(key, holder, lease)) is not None:
            self._check_stop()
            self._sleep(wait)
        try:
            yield
        finally:
            self._give_back(key, holder)

    def _take(self, key: str, holder: uuid.UUID, lease: float) -> float | None:
        """None when the slot was taken, else the seconds to wait before trying again."""
        with self._database.engine.begin() as connection:
            values = {"key": key, "holder": holder, "lease": lease}
            if connection.scalar(_TAKE, values) is not None:
                return None
            remaining = connection.scalar(_REMAINING_DELAY, {"key": key})
        # None: another request is in flight, and its end is not known.
        return POLL_SECONDS if remaining is None else min(max(remaining, 0.0), POLL_SECONDS)

    def _give_back(self, key: str, holder: uuid.UUID) -> None:
        try:
            with self._database.engine.begin() as connection:
                values = {"key": key, "holder": holder, "delay": self._delay}
                connection.execute(_GIVE_BACK, values)
        except SQLAlchemyError as error:
            # The request is over and its result is good. The lease keeps the domain closed until
            # it ends, so nothing is sent too early.
            logger.warning("A crawl slot was not given back (%s)", type(error).__name__)
