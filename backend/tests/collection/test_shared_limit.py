"""#96: the per-domain rate limit is shared by all worker processes, and fails safely.

The process tests start real worker processes, each with its own connections to PostgreSQL.
"""

import json
import multiprocessing
import os
import time
import uuid
from collections.abc import Iterator
from itertools import pairwise
from pathlib import Path
from typing import Any

import httpx2
import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import OperationalError

from app.collection import limiter as limiter_module
from app.collection.limiter import DomainRateLimiter, slot_key
from app.collection.settings import CollectionSettings
from app.collection.stage import make_collection_stage
from app.crawl import EmptySuppressionList, PermittedFetcher, build_client
from app.db import Database, make_engine
from app.http_client import FetchSettings
from app.runs.executor import RunEnvironment, execute_run
from app.runs.stages import DEFAULT_STAGES, RunStopped, StageContext, no_op
from tests.collection.support import CONTACT, HOST, OTHER, RESOLVER, html
from tests.collection.test_stage import set_website
from tests.factories import create_organisation
from tests.http_client.support import MockSite, redirect
from tests.redaction.support import fake_redactor
from tests.runs_support import create_run, get_run

SPAWN = multiprocessing.get_context("spawn")
DELAY = 0.3
REQUEST_SECONDS = 0.1
LONGEST = 10.0
PAGES = {
    (HOST, "/"): html("<h1>Acme Supplies SA</h1><a href='/about'>About</a>"),
    (HOST, "/about"): html("<p>Acme Supplies SA, a family business.</p>"),
}


def limiter(engine: Engine, delay: float = 0.0, **kw: Any) -> DomainRateLimiter:
    return DomainRateLimiter(Database(None, engine), delay, **kw)


def rows(engine: Engine) -> dict[str, Any]:
    with engine.connect() as connection:
        return {row.domain_hash: row for row in connection.execute(text("TABLE crawl_slots"))}


def logging_site(log: Path) -> MockSite:
    """A site whose every request takes a while; its start and end go to `log`. The monotonic
    clock is the machine's, so the times of two processes compare."""

    def slow(request: httpx2.Request) -> None:
        start = time.monotonic()
        time.sleep(REQUEST_SECONDS)
        line = {
            "pid": os.getpid(),
            "path": request.url.path,
            "start": start,
            "end": time.monotonic(),
        }
        with log.open("a") as file:
            file.write(json.dumps(line) + "\n")

    site = MockSite(PAGES)
    site.error = slow
    return site


# --- in the worker processes -------------------------------------------------------------------


def _started_file(log: Path, pid: int | None) -> Path:
    return log.with_name(f"started-{pid}")


def _collect(url: str, run_id: uuid.UUID, organisation_id: uuid.UUID, log: str, gate: Any) -> None:
    from app.redaction import engine as redaction_engine

    redaction_engine._REDACTOR = fake_redactor()
    site = logging_site(Path(log))
    stage = make_collection_stage(
        CONTACT,
        CollectionSettings(min_delay_seconds=DELAY, backoff_seconds=0),
        client_factory=lambda **kw: build_client(
            CONTACT, resolver=RESOLVER, inner_transport=site.transport, **kw
        ),
    )
    database = Database(None, make_engine(url))
    gate.wait(60)
    _started_file(Path(log), os.getpid()).write_text(str(time.monotonic()))
    stage(StageContext(run_id, organisation_id, "collection", database, None, lambda: None))


def _take_and_die(url: str) -> None:
    limiter_module.LEASE_MARGIN_SECONDS = 0.5
    with DomainRateLimiter(Database(None, make_engine(url)), 0.0).slot(HOST, 1.0):
        os._exit(9)  # as a killed worker: nothing is given back


# --- two processes -----------------------------------------------------------------------------


def test_two_collection_runs_in_two_processes_share_the_limit(
    engine: Engine, database_url: str, tmp_path: Path
) -> None:
    log = tmp_path / "requests.jsonl"
    gate = SPAWN.Barrier(2)
    workers = []
    for _ in range(2):
        organisation_id = create_organisation(engine)
        run_id = create_run(engine, organisation_id)
        set_website(engine, run_id, f"https://{HOST}")
        workers.append(
            SPAWN.Process(
                target=_collect, args=(database_url, run_id, organisation_id, str(log), gate)
            )
        )
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(90)
    assert [worker.exitcode for worker in workers] == [0, 0]

    seen = sorted((json.loads(line) for line in log.read_text().splitlines()), key=_start)
    by_process = [[r for r in seen if r["pid"] == worker.pid] for worker in workers]
    for requests in by_process:  # the permission checks are requests like the others
        assert {"/robots.txt", "/.well-known/tdmrep.json", "/", "/about"} <= {
            r["path"] for r in requests
        }
    # The runs really were simultaneous: each began before the other had finished. Their requests
    # need not alternate: the limit does not say whose turn is next, so one may wait for all of
    # the other's.
    started = [float(_started_file(log, worker.pid).read_text()) for worker in workers]
    assert max(started) < min(p[-1]["end"] for p in by_process)
    gaps = [after["start"] - before["end"] for before, after in pairwise(seen)]
    assert min(gaps) >= DELAY - 0.02  # 20 ms: the clocks of the database and of this machine


def _start(request: dict[str, Any]) -> float:
    return float(request["start"])


def test_the_slot_of_a_worker_that_died_is_free_again_after_its_lease(
    engine: Engine, database_url: str
) -> None:
    worker = SPAWN.Process(target=_take_and_die, args=(database_url,))
    worker.start()
    worker.join(60)
    assert worker.exitcode == 9
    held = rows(engine)[slot_key(HOST)]
    assert held.holder is not None

    with limiter(engine).slot(HOST, LONGEST):
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT clock_timestamp()")) >= held.lease_expires_at


# --- the slot ----------------------------------------------------------------------------------


def test_another_domain_does_not_wait_and_www_is_the_same_website(engine: Engine) -> None:
    class Waited(Exception):
        pass

    def waited() -> None:
        raise Waited

    first, second = limiter(engine, 60.0), limiter(engine, 60.0, check_stop=waited)
    with first.slot(HOST, LONGEST):
        with second.slot(OTHER, LONGEST):
            pass
        with pytest.raises(Waited), second.slot(f"WWW.{HOST}", LONGEST):
            pass
    with pytest.raises(Waited), second.slot(HOST, LONGEST):  # free, but the delay is running
        pass


def test_stopping_a_run_ends_its_wait_and_leaves_the_slot_to_its_holder(engine: Engine) -> None:
    checks: list[int] = []

    def check_stop() -> None:
        checks.append(1)
        if len(checks) == 3:
            raise RunStopped

    holder, waiting = limiter(engine), limiter(engine, check_stop=check_stop, sleep=lambda _s: None)
    with holder.slot(HOST, LONGEST):
        before = rows(engine)
        with pytest.raises(RunStopped), waiting.slot(HOST, LONGEST):
            pytest.fail("the slot was given to two requests")
        assert rows(engine) == before


def test_no_connection_is_held_during_the_request(engine: Engine) -> None:
    with limiter(engine).slot(HOST, LONGEST):
        assert engine.pool.checkedout() == 0  # type: ignore[attr-defined]


def test_the_slot_is_free_after_a_request_that_failed(engine: Engine) -> None:
    with pytest.raises(ValueError), limiter(engine).slot(HOST, LONGEST):
        raise ValueError
    assert rows(engine)[slot_key(HOST)].holder is None


def test_the_table_names_no_domain_and_old_rows_are_removed(engine: Engine) -> None:
    with limiter(engine).slot(HOST, LONGEST), limiter(engine).slot(OTHER, LONGEST):
        pass
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE crawl_slots SET next_request_at = now() - interval '2 hours', "
                "lease_expires_at = now() - interval '2 hours' WHERE domain_hash = :key"
            ),
            {"key": slot_key(HOST)},
        )
    limiter(engine)
    assert set(rows(engine)) == {slot_key(OTHER)}
    assert OTHER not in slot_key(OTHER)


# --- the database is unavailable ---------------------------------------------------------------


@pytest.fixture
def dead_engine() -> Iterator[Engine]:
    dead = make_engine("postgresql://nobody@127.0.0.1:1/none")
    yield dead
    dead.dispose()


def test_without_the_database_no_request_is_sent_and_the_run_pauses(
    engine: Engine, dead_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the limit loses its database, after the domain's first two requests: the rest of the
    run could go on, and must not."""
    run_id = create_run(engine, create_organisation(engine))
    set_website(engine, run_id, f"https://{HOST}")
    site = MockSite(PAGES)
    take = DomainRateLimiter._take

    def failing(self: DomainRateLimiter, *args: Any) -> float | None:
        if len(site.seen) == 2:
            self._database = Database(None, dead_engine)
        return take(self, *args)

    monkeypatch.setattr(DomainRateLimiter, "_take", failing)
    stage = make_collection_stage(
        CONTACT,
        CollectionSettings(min_delay_seconds=0, backoff_seconds=0),
        client_factory=lambda **kw: build_client(
            CONTACT, resolver=RESOLVER, inner_transport=site.transport, **kw
        ),
    )
    stages = {**DEFAULT_STAGES, "collection": stage, "extraction": no_op, "assessment": no_op}
    execute_run(RunEnvironment(Database(None, engine), stages, None, lambda: None), run_id)

    run = get_run(engine, run_id)
    assert (run.status, run.pause_dependency) == ("paused", "database")
    assert len(site.seen) == 2


def test_a_slot_that_cannot_be_given_back_stays_closed_until_its_lease_ends(
    engine: Engine, dead_engine: Engine
) -> None:
    broken = limiter(engine)
    with broken.slot(HOST, LONGEST):
        broken._database = Database(None, dead_engine)  # the result of the request is kept
    assert rows(engine)[slot_key(HOST)].holder is not None


def test_a_limiter_cannot_be_made_without_a_database(dead_engine: Engine) -> None:
    with pytest.raises(OperationalError):
        limiter(dead_engine)


# --- the client takes a slot for every request --------------------------------------------------


def test_every_request_takes_a_slot_and_the_wait_is_not_time_of_the_website(
    engine: Engine,
) -> None:
    """Permission checks and redirect hops included, one after the other; a wait longer than the
    time allowed for the fetch does not make the website look slow."""
    site = MockSite({(HOST, "/"): redirect(f"https://{OTHER}/new"), (OTHER, "/new"): html("ok")})
    client = build_client(
        CONTACT,
        FetchSettings(timeout_seconds=0.25),
        resolver=RESOLVER,
        inner_transport=site.transport,
        slot=limiter(engine, 0.4).slot,
    )
    started = time.monotonic()
    result = PermittedFetcher(client, EmptySuppressionList(), lambda _p: None).fetch(
        f"https://{HOST}/", max_bytes=1000
    )

    assert result.status == "fetched" and result.final_url == f"https://{OTHER}/new"
    assert len(site.seen) == 6  # robots.txt, tdmrep.json and the page, on each domain
    assert time.monotonic() - started >= 4 * 0.4  # two waits on each domain
    assert set(rows(engine)) == {slot_key(HOST), slot_key(OTHER)}


def test_redirects_followed_by_the_client_take_one_slot_each(engine: Engine) -> None:
    site = MockSite({(HOST, "/a"): redirect("/b"), (HOST, "/b"): html("ok")})
    client = build_client(
        CONTACT,
        FetchSettings(timeout_seconds=0.25),
        resolver=RESOLVER,
        inner_transport=site.transport,
        slot=limiter(engine, 0.4).slot,
    )

    assert client.get(f"https://{HOST}/a").text.count("ok") == 1
    assert client.waited_seconds >= 0.39
