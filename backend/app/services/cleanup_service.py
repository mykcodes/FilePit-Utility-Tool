"""Scheduled expiration cleanup and orphan file sweep service."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy.orm import sessionmaker, Session

from app.config import Settings
from app.database.base import utcnow
from app.database.repositories.file_repo import FileRepository
from app.database.repositories.job_repo import JobRepository
from app.database.repositories.session_repo import SessionRepository
from app.storage.base import StorageBackend

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CleanupReport:
    purged_files: int
    expired_jobs: int
    deactivated_sessions: int
    removed_orphan_keys: int
    removed_stale_workdirs: int


class CleanupService:
    """Safely cleans expired uploads/outputs, stale temp directories, and expired jobs."""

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

    def run_cleanup(self) -> CleanupReport:
        now = utcnow()
        purged_files = 0
        removed_orphans = 0

        with self._session_factory() as db:
            job_repo = JobRepository(db)
            file_repo = FileRepository(db)
            session_repo = SessionRepository(db)

            expired_jobs = job_repo.expire_finished_jobs(now)
            deactivated_sessions = session_repo.deactivate_expired()

            expired_files = file_repo.list_expired_for_cleanup(now)
            for file_rec in expired_files:
                try:
                    self._storage.delete(file_rec.storage_key)
                except Exception as exc:
                    logger.warning(
                        "Failed deleting expired file key=%s: %s",
                        file_rec.storage_key,
                        exc,
                    )
                    continue
                file_repo.mark_storage_purged(file_rec, deleted_at=now)
                purged_files += 1

            active_keys = file_repo.list_active_storage_keys()

        # Sweep any orphaned objects left on disk without active DB metadata
        for stored_key in self._storage.list_keys():
            if stored_key not in active_keys:
                try:
                    if self._storage.delete(stored_key):
                        removed_orphans += 1
                except Exception as exc:
                    logger.warning("Failed deleting orphaned storage key=%s: %s", stored_key, exc)

        # Clean stale temporary work directories older than failed_temp_retention_seconds
        removed_workdirs = 0
        for stale_dir in self._storage.list_stale_workdirs(self._settings.failed_temp_retention_seconds):
            try:
                self._storage.cleanup_workdir(stale_dir)
                removed_workdirs += 1
            except Exception as exc:
                logger.warning("Failed cleaning stale workdir: %s", exc)

        report = CleanupReport(
            purged_files=purged_files,
            expired_jobs=expired_jobs,
            deactivated_sessions=deactivated_sessions,
            removed_orphan_keys=removed_orphans,
            removed_stale_workdirs=removed_workdirs,
        )
        if any((
            report.purged_files,
            report.expired_jobs,
            report.deactivated_sessions,
            report.removed_orphan_keys,
            report.removed_stale_workdirs,
        )):
            logger.info(
                "Cleanup cycle completed: purged_files=%d expired_jobs=%d deactivated_sessions=%d orphans=%d workdirs=%d",
                report.purged_files,
                report.expired_jobs,
                report.deactivated_sessions,
                report.removed_orphan_keys,
                report.removed_stale_workdirs,
            )
        return report
