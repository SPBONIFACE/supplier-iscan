"""Logs and telemetry of a deletion carry ids and counts only (#43, criterion 4): never a supplier
name, a domain or a URL, for a profile deletion, an organisation-wide request and a failed one."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from app.config import Settings
from app.deletion import job as deletion_job
from tests.auth_support import send_with_session
from tests.deletion.support import add_identity_chat, full_profile
from tests.factories import create_organisation, create_session, create_user
from tests.runs_support import work
from tests.telemetry.conftest import Recording

UNCONFIRMED = "Quillon Fasteners Ltd"


def _drain(engine: Engine, settings: Settings) -> None:
    while work(engine, settings):
        pass


def test_deletions_log_and_trace_ids_and_counts_only(
    client: TestClient,
    engine: Engine,
    settings: Settings,
    recording: Recording,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    organisation_id = create_organisation(engine, name="Acme Buyers")
    token = create_session(engine, create_user(engine, organisation_id=organisation_id).id)
    first = full_profile(engine, organisation_id)
    second = full_profile(engine, organisation_id, "Other Pumps SA", "other-pumps.example")
    running = full_profile(
        engine, organisation_id, "Running Gears AG", "running-gears.example", status="running"
    )
    add_identity_chat(engine, organisation_id, UNCONFIRMED)

    assert send_with_session(client, "DELETE", f"/runs/{first.run_id}", token).status_code == 204

    # A failed attempt, then the request completes on its retry.
    original = deletion_job.run_request
    attempts = {"count": 0}

    def flaky(*args: Any) -> Any:
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError(f"{second.legal_name} at https://www.{second.domain}/")
        return original(*args)

    monkeypatch.setattr(deletion_job, "run_request", flaky)
    response = send_with_session(
        client,
        "POST",
        "/organisation/data-deletion",
        token,
        json={"organisation_name": "Acme Buyers"},
    )
    assert response.status_code == 202
    _drain(engine, settings)
    assert attempts["count"] == 2

    everything = recording.everything()
    for needle in (*first.needles, *second.needles, *running.needles, UNCONFIRMED, "https://"):
        assert needle not in everything, needle
    names = {span.name for span in recording.spans()}
    assert {"deletion.profile", "deletion.organisation", "job.process"} <= names
    profile_span = next(span for span in recording.spans() if span.name == "deletion.profile")
    assert dict(profile_span.attributes or {}) == {"iscan.run_id": str(first.run_id)}
    messages = [entry["message"] for entry in recording.logs()]
    assert f"Profile {first.run_id} deleted: profiles=1, buyer_inputs=3, " in " ".join(messages)
    assert any("attempt 1 failed (RuntimeError)" in message for message in messages)
    assert any(message.endswith(": completed") for message in messages)
