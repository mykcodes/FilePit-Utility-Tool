"""Pytest configuration and isolated application/worker test fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.workers.worker import JobExecutionRunner


@pytest.fixture()
def test_settings(tmp_path: Path) -> Settings:
    """Provide isolated SQLite database and temporary storage directory per test."""
    storage_dir = tmp_path / "storage"
    db_path = tmp_path / "test_workspace.db"
    return Settings(
        app_env="test",
        database_url=f"sqlite:///{db_path.as_posix()}",
        storage_dir=storage_dir,
        max_upload_size_bytes=5 * 1024 * 1024,  # 5 MiB in tests for easy size cap tests
        upload_retention_seconds=3600,
        output_retention_seconds=3600,
        failed_temp_retention_seconds=60,
        cleanup_interval_seconds=300,
        rate_limit_enabled=False,
        session_secret_key="test-ephemeral-signing-key-not-used-in-prod",
        log_level="WARNING",
    )


@pytest.fixture()
def app_instance(test_settings: Settings):
    return create_app(settings=test_settings)


@pytest.fixture()
def client(app_instance):
    with TestClient(app_instance) as test_client:
        yield test_client


@pytest.fixture()
def runner(app_instance) -> JobExecutionRunner:
    container = app_instance.state.container
    return JobExecutionRunner(
        settings=container.settings,
        session_factory=container.session_factory,
        storage=container.storage,
        registry=container.registry,
    )
