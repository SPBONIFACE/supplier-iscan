"""The worker process (spec, Architecture constraints): `python -m app.worker`.

It claims jobs from the PostgreSQL queue (`app.queue`) one at a time and executes them. Run as
many worker processes as needed: a job is never claimed twice, and a job whose worker died is
claimed again after the lease timeout (`RUN_LEASE_SECONDS`).

`python -m app.worker --until-empty` (drain mode, #200) processes queued jobs and exits with code 0
once the queue has stayed empty for one poll interval (`WORKER_POLL_SECONDS`): the hosted worker is
a Cloud Run job that the API starts when it queues work. Without the flag the worker runs until it
is stopped (local Docker Compose).

In drain mode with telemetry export on, it waits `SIDECAR_FLUSH_SECONDS` before exiting (#53).
"""

import argparse
import logging
import os
import signal
import sys
import threading
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from app import queue
from app.assessment.drafting import ASSESSMENT_JOB, run_draft_job
from app.config import CRAWLER_CONTACT_URL, ConfigurationError, Settings, load_settings
from app.db import Database, utc_now
from app.deletion.job import DELETION_JOB
from app.deletion.job import process_job as process_deletion_job
from app.providers import Providers
from app.runs.error_codes import RunFault
from app.runs.executor import (
    INTERRUPTED,
    RUN_JOB,
    RunEnvironment,
    count_finished,
    execute_run,
    fail_run,
)
from app.runs.stages import DEFAULT_STAGES, LeaseLost, Stage
from app.suppression.job import SUPPRESSION_JOB
from app.suppression.job import process_job as process_suppression_job
from app.telemetry import TRACEPARENT, context_from_traceparent, core, span
from app.telemetry.logs import configure_logging
from app.telemetry.setup import configure

logger = logging.getLogger(__name__)

# A job claimed more often than this keeps killing its worker: its run is ended, not retried.
MAX_ATTEMPTS = 3

# Time left, in drain mode, between the last export and the exit (#53). The collector sidecar
# batches for 5 s (deploy/collector/config.yaml), then needs time to send; Cloud Run kills it a
# few seconds after the worker exits, and what it still holds is lost.
SIDECAR_FLUSH_SECONDS = 10

# Runs one drafting job (fit or recommendations, #26): database, providers, run id, part, beat.
Drafter = Callable[[Database, Providers | None, uuid.UUID, str, Callable[[], None]], None]


def default_drafter(
    database: Database,
    providers: Providers | None,
    run_id: uuid.UUID,
    part: str,
    beat: Callable[[], None],
) -> None:
    """The drafting job with the profile definition and the prompt set of the settings."""
    from app.main import load_definition, load_prompts

    settings = load_settings()
    run_draft_job(
        database, providers, load_definition(settings), load_prompts(settings), run_id, part, beat
    )


def work_once(
    database: Database,
    settings: Settings,
    worker_id: str,
    stages: Mapping[str, Stage] = DEFAULT_STAGES,
    providers: Providers | None = None,
    now: Callable[[], datetime] = utc_now,
    drafter: Drafter = default_drafter,
) -> bool:
    """Claim and execute one job. False when there was none."""
    with database.session() as db:
        job = queue.claim(
            db,
            worker_id,
            settings.run_lease,
            now(),
            (RUN_JOB, ASSESSMENT_JOB, SUPPRESSION_JOB, DELETION_JOB),
        )
    if job is None:
        return False
    if job.kind == SUPPRESSION_JOB:
        # Applying a suppression entry to existing profiles (#46): no run involved.
        return process_suppression_job(database, worker_id, settings.run_lease, now, job)
    if job.kind == DELETION_JOB:
        # Deleting all the organisation's profile data (#43): no single run involved.
        return process_deletion_job(database, worker_id, settings.run_lease, now, job)
    run_id = uuid.UUID(job.payload["run_id"])
    # The job carries the trace of the request that queued it: the worker continues it.
    with span(
        "job.process",
        {
            "iscan.job_kind": job.kind,
            "iscan.job_attempt": job.attempts,
            "iscan.run_id": str(run_id),
        },
        parent=context_from_traceparent(job.payload.get(TRACEPARENT)),
    ):
        return _process(database, settings, worker_id, stages, providers, now, drafter, job, run_id)


def _process(
    database: Database,
    settings: Settings,
    worker_id: str,
    stages: Mapping[str, Stage],
    providers: Providers | None,
    now: Callable[[], datetime],
    drafter: Drafter,
    job: Any,
    run_id: uuid.UUID,
) -> bool:
    def beat() -> None:
        with database.session() as db:
            if not queue.heartbeat(db, job.id, worker_id, settings.run_lease, now()):
                raise LeaseLost

    if job.kind == ASSESSMENT_JOB:
        return _draft_part(database, drafter, providers, job, worker_id, run_id, beat, now)

    try:
        if job.attempts > MAX_ATTEMPTS:
            logger.error("Run %s: job claimed %s times, run ended", run_id, job.attempts)
            with count_finished(database, run_id):
                fail_run(database, run_id, INTERRUPTED, RunFault("interrupted"))
        else:
            execute_run(RunEnvironment(database, stages, providers, beat), run_id)
    except LeaseLost:
        logger.warning("Run %s: lease lost, another worker owns the job", run_id)
        return True
    except SQLAlchemyError:
        # The database failed while the run was being saved: the lease will expire and the job
        # will be claimed again, and the run continues from its stage.
        logger.error("Run %s: database error, the job will be reclaimed", run_id, exc_info=True)
        return True
    with database.session() as db:
        queue.finish(db, job.id, worker_id, now())
    return True


def _draft_part(
    database: Database,
    drafter: Drafter,
    providers: Providers | None,
    job: Any,
    worker_id: str,
    run_id: uuid.UUID,
    beat: Callable[[], None],
    now: Callable[[], datetime],
) -> bool:
    """One drafting job. The run itself is not touched: a failure ends the job, the member asks
    again (nothing is stored by a failed draft)."""
    ok = True
    try:
        if job.attempts > MAX_ATTEMPTS:
            raise RuntimeError("claimed too many times")
        drafter(database, providers, run_id, str(job.payload.get("part")), beat)
    except LeaseLost:
        logger.warning("Run %s: lease lost, another worker owns the drafting job", run_id)
        return True
    except SQLAlchemyError:
        logger.error("Run %s: database error, the drafting job will be reclaimed", run_id)
        return True
    except ConfigurationError:
        logger.error("Run %s: drafting not configured", run_id, exc_info=True)
        ok = False
    except Exception as error:
        # A provider outage or an unexpected failure: no detail of the prompt is logged.
        logger.warning("Run %s: drafting failed (%s)", run_id, type(error).__name__)
        ok = False
    with database.session() as db:
        queue.finish(db, job.id, worker_id, now(), ok=ok)
    return True


def drain(
    work: Callable[[], bool], stopping: threading.Event, poll_seconds: float, until_empty: bool
) -> None:
    """The worker loop. `work` claims and executes one job (False when there was none); the loop
    ends when `stopping` is set (SIGTERM, SIGINT).

    In drain mode, an empty poll is followed by one poll interval and one more poll: if that one is
    empty too, the queue stayed empty for one poll interval and the loop ends. A database error
    counts as an empty poll, so that an unreachable database does not keep a billed execution
    alive: the work stays queued for the next execution.
    """
    empty_polls = 0
    while not stopping.is_set():
        try:
            if work():
                empty_polls = 0
                continue
            empty_polls += 1
        except SQLAlchemyError:
            # Database down or not migrated yet: wait, as for an empty queue.
            logger.warning("Worker: the database is unavailable")
            empty_polls += 1
        if until_empty and empty_polls >= 2:
            logger.info("Worker: the queue stayed empty for one poll interval, exiting")
            return
        stopping.wait(poll_seconds)


def main(argv: Sequence[str] = ()) -> None:
    parser = argparse.ArgumentParser(prog="python -m app.worker")
    parser.add_argument(
        "--until-empty",
        action="store_true",
        help="exit once the queue has stayed empty for one poll interval",
    )
    arguments = parser.parse_args(argv)
    settings = load_settings()
    configure_logging("worker")
    if not settings.database_url:
        raise SystemExit("DATABASE_URL is not set")
    if not settings.crawler_contact_url:
        raise SystemExit(f"{CRAWLER_CONTACT_URL} is not set: collection cannot start without it")
    before_import = core.current()
    from app.main import load_providers  # imported here: it builds the API's providers

    # Importing `app.main` installs the API's telemetry (once: the module is then cached). The
    # worker's own replaces it, so that it counts in, labels and shuts down the same instance.
    imported = core.current()
    telemetry = configure("worker", settings)
    if imported is not before_import:
        imported.shutdown()

    database = Database(
        settings.database_url, statement_timeout_seconds=settings.database_statement_timeout_seconds
    )
    providers = load_providers(settings, database)
    worker_id = f"worker-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    stopping = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stopping.set())
    logger.info("Worker %s started", worker_id)
    drain(
        lambda: work_once(database, settings, worker_id, providers=providers),
        stopping,
        settings.worker_poll_seconds,
        arguments.until_empty,
    )
    database.dispose()
    telemetry.shutdown()  # sends what is left; bounded by the export timeout
    # Not after SIGTERM or SIGINT (Cloud Run then gives 10 s in all); a signal ends the wait.
    if arguments.until_empty and settings.telemetry_endpoint and not stopping.is_set():
        logger.info("Worker %s: leaving the telemetry sidecar time to send", worker_id)
        stopping.wait(SIDECAR_FLUSH_SECONDS)
    logger.info("Worker %s stopped", worker_id)


if __name__ == "__main__":
    main(sys.argv[1:])
