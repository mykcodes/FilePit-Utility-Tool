"""Startup and periodic crash recovery for interrupted jobs and orphaned temp directories."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.database.repositories.job_repo import JobRepository
from app.services.cleanup_service import CleanupReport, CleanupService
from app.storage.base import StorageBackend

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class RecoveryReport:
    requeued_jobs: int
    failed_stale_jobs: int
    cleanup: CleanupReport | None = None


class RecoveryService:
    """Recovers stale jobs interrupted by crashes/restarts and sweeps stale temp directories."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: sessionmaker[Session],
        storage: StorageBackend,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._storage = storage
        self._cleanup = CleanupService(
            settings=settings,
            session_factory=session_factory,
            storage=storage,
        )

    def recover_stale_jobs(self) -> tuple[int, int]:
        with self._session_factory() as db:
            repo = JobRepository(db)
            requeued, failed = repo.recover_stale_jobs(self._settings.job_stale_timeout_seconds)
        if requeued or failed:
            logger.warning(
                "Recovered stale processing jobs: requeued=%d failed=%d",
                requeued,
                failed,
            )
        return requeued, failed

    def recover_on_startup(self) -> RecoveryReport:
        requeued, failed = self.recover_stale_jobs()
        cleanup_report: CleanupReport | None = None
        if self._settings.cleanup_on_startup:
            cleanup_report = self._cleanup.run_cleanup()
        return RecoveryReport(
            requeued_jobs=requeued,
            failed_stale_jobs=failed,
            cleanup=cleanup_report,
        )
