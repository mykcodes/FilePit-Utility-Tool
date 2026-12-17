"""Queue dispatcher abstraction supporting local DB queue and future Redis/Celery brokers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from sqlalchemy.orm import Session

from app.config import Settings
from app.core.exceptions import AppError
from app.database.models.job import ProcessingJob
from app.database.repositories.job_repo import JobRepository


class JobQueueDispatcher(ABC):
    """Queue submission contract decoupling API endpoints from broker implementations."""

    @abstractmethod
    def enqueue(
        self,
        *,
        db: Session,
        session_id: str,
        input_file_id: str,
        additional_file_ids: list[str],
        engine_name: str,
        operation: str,
        output_format: str,
        parameters: dict[str, Any],
        user_id: str | None = None,
    ) -> ProcessingJob:
        """Persist and enqueue a processing job for worker execution."""


class DatabaseQueueDispatcher(JobQueueDispatcher):
    """Durable SQL-backed job dispatcher (zero external broker dependencies)."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def enqueue(
        self,
        *,
        db: Session,
        session_id: str,
        input_file_id: str,
        additional_file_ids: list[str],
        engine_name: str,
        operation: str,
        output_format: str,
        parameters: dict[str, Any],
        user_id: str | None = None,
    ) -> ProcessingJob:
        repo = JobRepository(db)
        return repo.create(
            session_id=session_id,
            user_id=user_id,
            input_file_id=input_file_id,
            additional_file_ids=additional_file_ids,
            engine_name=engine_name,
            operation=operation,
            output_format=output_format,
            parameters=parameters,
            max_attempts=1 + self._settings.job_max_retries,
            retention_seconds=self._settings.output_retention_seconds,
        )


class RedisQueueDispatcher(JobQueueDispatcher):
    """Architectural stub for future Redis/Celery distributed job queue integration."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def enqueue(self, **kwargs: Any) -> ProcessingJob:
        raise AppError(
            code="QUEUE_BACKEND_UNAVAILABLE",
            message=(
                "Redis/Celery queue dispatcher is architecturally reserved for horizontal scaling; "
                "use QUEUE_BACKEND=database for local monolithic operation."
            ),
            status_code=503,
        )


def create_queue_dispatcher(settings: Settings) -> JobQueueDispatcher:
    if settings.queue_backend == "database":
        return DatabaseQueueDispatcher(settings)
    if settings.queue_backend == "redis":
        return RedisQueueDispatcher(settings)
    raise ValueError(f"Unsupported queue backend: {settings.queue_backend}")
