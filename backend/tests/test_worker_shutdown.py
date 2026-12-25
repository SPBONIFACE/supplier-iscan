"""The end of the worker process (#53): its own telemetry, shut down, then time for the sidecar.

Nothing here sleeps for the real wait: in process the event records it, and the real process is
stopped by a signal while it waits.
"""

import json
import logging
import os
import queue as line_queue
import signal
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from sqlalchemy import Engine, text

from app import main as app_main
from app import worker
from app.db import Database
from app.telemetry import core
from app.telemetry.logs import _HANDLER_NAME
from tests.factories import create_organisation
from tests.runs_support import create_run, jobs_of

BACKEND = Path(__file__).resolve().parents[1]
SIGNALS = (signal.SIGTERM, signal.SIGINT)


# --- in process: the order, and when there is no wait -------------------------------------------


@pytest.fixture
def process_state() -> Iterator[None]:
    """`main` replaces the telemetry, the log handler and the signal handlers: put them back."""
    telemetry = core.current()
    handlers = {signum: signal.getsignal(signum) for signum in SIGNALS}
    root = logging.getLogger()
    log_handlers = list(root.handlers)
    yield
    core.install(telemetry)
    root.handlers[:] = log_handlers
    for signum, handler in handlers.items():
        signal.signal(signum, handler)


class Ran:
    def __init__(self) -> None:
        self.events: list[str] = []
        self.installed: list[core.Telemetry] = []
        self.shut_down: list[core.Telemetry] = []
        self.log_services: list[str] = []


def run_main(
    monkeypatch: pytest.MonkeyPatch,
    arguments: list[str],
    *,
    export: bool = True,
    stopped: bool = False,
) -> Ran:
    ran = Ran()
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@127.0.0.1:1/db")
    monkeypatch.setenv("CRAWLER_CONTACT_URL", "https://example.org/crawler")
    if export:
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:1")
    else:
        monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)

    class Event(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            ran.events.append(f"wait {timeout}")
            return self.is_set()

    def drain(work: Any, stopping: threading.Event, poll: float, until_empty: bool) -> None:
        # The stages import from app.main while a run executes: the module is cached.
        from app.main import load_definition  # noqa: F401

        ran.installed.append(core.current())
        formatter = next(
            h.formatter for h in logging.getLogger().handlers if h.get_name() == _HANDLER_NAME
        )
        ran.log_services.append(getattr(formatter, "_service", ""))
        if stopped:
            stopping.set()

    def shutdown(telemetry: core.Telemetry) -> None:
        ran.shut_down.append(telemetry)
        ran.events.append(f"shutdown {telemetry.service}")

    monkeypatch.setattr(worker, "threading", SimpleNamespace(Event=Event))
    monkeypatch.setattr(worker, "drain", drain)
    monkeypatch.setattr(app_main, "load_providers", lambda settings, database: None)
    monkeypatch.setattr(core.Telemetry, "shutdown", shutdown)
    monkeypatch.setattr(Database, "dispose", lambda self: ran.events.append("dispose"))

    worker.main(arguments)
    return ran


def test_the_installed_telemetry_is_the_workers_and_is_shut_down_before_the_wait(
    monkeypatch: pytest.MonkeyPatch, process_state: None
) -> None:
    ran = run_main(monkeypatch, ["--until-empty"])

    assert [telemetry.service for telemetry in ran.installed] == ["worker"]
    assert ran.shut_down == ran.installed
    assert ran.log_services == ["worker"]
    assert ran.events == ["dispose", "shutdown worker", f"wait {worker.SIDECAR_FLUSH_SECONDS}"]


@pytest.mark.parametrize(
    ("arguments", "export", "stopped"),
    [
        (["--until-empty"], False, False),  # nothing is exported
        ([], True, False),  # not drain mode
        (["--until-empty"], True, True),  # SIGTERM or SIGINT
    ],
    ids=["export off", "always on", "stopped"],
)
def test_no_wait(
    monkeypatch: pytest.MonkeyPatch,
    process_state: None,
    arguments: list[str],
    export: bool,
    stopped: bool,
) -> None:
    ran = run_main(monkeypatch, arguments, export=export, stopped=stopped)

    assert ran.events == ["dispose", "shutdown worker"]


# --- the real process ---------------------------------------------------------------------------


class Collector(BaseHTTPRequestHandler):
    """Stands for the sidecar: keeps the metric exports it receives."""

    exports: list[ExportMetricsServiceRequest]

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/v1/metrics":
            self.exports.append(ExportMetricsServiceRequest.FromString(body))
        self.send_response(200)
        self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        pass


@pytest.fixture
def collector() -> Iterator[tuple[str, list[ExportMetricsServiceRequest]]]:
    exports: list[ExportMetricsServiceRequest] = []
    handler = type("Handler", (Collector,), {"exports": exports})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}", exports
    server.shutdown()
    server.server_close()


# `python -m app.worker --until-empty`, printing each telemetry that is shut down.
WORKER = """
import runpy, sys
from app.telemetry import core

real = core.Telemetry.shutdown

def shutdown(self):
    print("shutdown of", self.service, file=sys.stderr, flush=True)
    real(self)

core.Telemetry.shutdown = shutdown
sys.argv = ["worker", "--until-empty"]
runpy.run_module("app.worker", run_name="__main__")
"""


def test_the_worker_process_sends_its_metrics_then_waits_and_a_signal_ends_the_wait(
    engine: Engine,
    database_url: str,
    collector: tuple[str, list[ExportMetricsServiceRequest]],
) -> None:
    endpoint, exports = collector
    create_run(engine, create_organisation(engine))
    with engine.begin() as connection:
        # A job claimed too often: the run is ended and counted, with no stage executed.
        connection.execute(text("UPDATE jobs SET attempts = :n"), {"n": worker.MAX_ATTEMPTS})
    environment = {
        "PATH": os.environ.get("PATH", ""),
        "DATABASE_URL": database_url,
        "CRAWLER_CONTACT_URL": "https://example.org/crawler",
        "RUN_BUDGET_EUR": "5",
        "WORKER_POLL_SECONDS": "1",
        "OTEL_EXPORTER_OTLP_ENDPOINT": endpoint,
    }
    process = subprocess.Popen(  # noqa: S603 - a fixed script, no user input
        [sys.executable, "-c", WORKER],
        cwd=BACKEND,
        env=environment,
        stderr=subprocess.PIPE,
        text=True,
    )
    lines: line_queue.Queue[str | None] = line_queue.Queue()

    def read() -> None:
        assert process.stderr is not None
        for line in process.stderr:
            lines.put(line)
        lines.put(None)

    threading.Thread(target=read, daemon=True).start()
    seen: list[str] = []
    try:
        while not seen or "time to send" not in seen[-1]:
            line = lines.get(timeout=60)
            assert line is not None, "the worker exited without waiting:\n" + "".join(seen)
            seen.append(line)

        # Sent before the wait began, by the worker's telemetry.
        finished = {
            (attribute.value.string_value, metric.name)
            for export in exports
            for resource in export.resource_metrics
            for attribute in resource.resource.attributes
            if attribute.key == "service.name"
            for scope in resource.scope_metrics
            for metric in scope.metrics
        }
        assert ("worker", core.RUNS_FINISHED) in finished
        assert {service for service, _ in finished} == {"worker"}
        assert process.poll() is None  # waiting

        process.send_signal(signal.SIGTERM)
        # Well under the wait: the signal ended it.
        assert process.wait(timeout=worker.SIDECAR_FLUSH_SECONDS / 2) == 0
    finally:
        process.kill()
        process.wait()

    # The API's instance, installed by the import, is closed first; the worker's own last.
    closed = [line.split()[-1] for line in seen if line.startswith("shutdown of")]
    assert closed == ["api", "worker"]
    logs = [json.loads(line) for line in seen if line.startswith("{")]
    started = next(i for i, log in enumerate(logs) if log["message"].endswith(" started"))
    assert {log["service"] for log in logs[started:]} == {"worker"}
    assert [job.state for job in jobs_of(engine)] == ["done"]
