"""A client whose instance has a document storage folder (a fresh temporary folder per test)."""

from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from app.config import Settings
from tests.support import make_client


@pytest.fixture
def storage_dir(tmp_path: Path) -> Path:
    return tmp_path / "documents"


@pytest.fixture
def settings(settings: Settings, storage_dir: Path) -> Settings:
    return replace(settings, document_storage_dir=str(storage_dir))


@pytest.fixture
def client(engine: Engine, settings: Settings) -> TestClient:
    return make_client(settings=settings, engine=engine)
