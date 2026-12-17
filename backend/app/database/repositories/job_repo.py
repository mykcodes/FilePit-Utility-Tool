"""Repository for ProcessingJob lifecycle, atomic claiming, recovery, and heartbeats."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select, text, update
from sqlalchemy.orm import Session

from app.core.constants import JobStatus
from app.database.base import utcnow
from app.database.models.job import ProcessingJob
from app.database.models.worker_heartbeat import WorkerHeartbeat


class JobRepository:
    """Data-access layer for ProcessingJob state transitions and worker coordination."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def create(
        self,
        *,
        session_id: str,
        input_file_id: str,
        additional_file_ids: list[str],
        engine_name: str,
        operation: str,
        output_format: str,
        parameters: dict[str, Any],
        max_attempts: int,
        retention_seconds: int,
        user_id: str | None = None,
    ) -> ProcessingJob:
        now = utcnow()
        job = ProcessingJob(
            session_id=session_id,
            user_id=user_id,
            input_file_id=input_file_id,
            additional_file_ids_json=additional_file_ids,
            engine_name=engine_name,
            operation=operation,
            output_format=output_format,
            parameters_json=parameters,
            status=JobStatus.QUEUED.value,
            progress_percent=0,
            progress_message="Queued for processing",
            attempt_count=0,
            max_attempts=max_attempts,
            cancel_requested=False,
            created_at=now,
            expires_at=now + timedelta(seconds=retention_seconds),
        )
        self.db.add(job)
        self.db.commit()
        self.db.refresh(job)
        return job

    def get_by_id(self, job_id: str) -> ProcessingJob | None:
        return self.db.get(ProcessingJob, job_id)

    def list_by_session(
        self,
        session_id: str,
        *,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ProcessingJob]:
        stmt = (
            select(ProcessingJob)
            .where(ProcessingJob.session_id == session_id)
            .order_by(ProcessingJob.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        if status:
            stmt = stmt.where(ProcessingJob.status == status)
        return list(self.db.scalars(stmt).all())

    def claim_next_queued_job(self, worker_id: str) -> ProcessingJob | None:
        """Atomically claim the oldest QUEUED job for processing by worker_id."""
        now = utcnow()
        dialect_name = self.db.bind.dialect.name if self.db.bind is not None else "sqlite"

        if dialect_name == "postgresql":
            stmt = (
                select(ProcessingJob)
                .where(
                    ProcessingJob.status == JobStatus.QUEUED.value,
                    ProcessingJob.cancel_requested.is_(False),
                )
                .order_by(ProcessingJob.created_at.asc())
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            job = self.db.scalar(stmt)
            if job is None:
                self.db.rollback()
                return None
            job.status = JobStatus.PROCESSING.value
            job.worker_id = worker_id
            job.started_at = now
            job.heartbeat_at = now
            job.attempt_count += 1
            job.progress_percent = 5
            job.progress_message = "Claimed by worker"
            self.db.commit()
            self.db.refresh(job)
            return job

        # SQLite atomic single-statement claim using UPDATE ... RETURNING
        claim_sql = text(
            """
            UPDATE processing_jobs
            SET
                status = :processing_status,
                worker_id = :worker_id,
                started_at = :now_ts,
                heartbeat_at = :now_ts,
                attempt_count = attempt_count + 1,
                progress_percent = 5,
                progress_message = 'Claimed by worker',
                error_code = NULL,
                error_message = NULL,
                error_details_json = NULL
            WHERE id = (
                SELECT id FROM processing_jobs
                WHERE status = :queued_status AND cancel_requested = 0
                ORDER BY created_at ASC
                LIMIT 1
            )
            AND status = :queued_status
            AND cancel_requested = 0
            RETURNING id
            """
        )
        row = self.db.execute(
            claim_sql,
            {
                "processing_status": JobStatus.PROCESSING.value,
                "queued_status": JobStatus.QUEUED.value,
                "worker_id": worker_id,
                "now_ts": now.isoformat(),
            },
        ).first()
        self.db.commit()
        if row is None:
            return None
        claimed = self.db.get(ProcessingJob, row[0])
        if claimed is not None:
            self.db.refresh(claimed)
        return claimed

    def update_progress(self, job_id: str, progress_percent: int, message: str | None = None) -> None:
        now = utcnow()
        stmt = (
            update(ProcessingJob)
            .where(
                ProcessingJob.id == job_id,
                ProcessingJob.status == JobStatus.PROCESSING.value,
            )
            .values(
                progress_percent=max(0, min(100, progress_percent)),
                progress_message=message,
                heartbeat_at=now,
            )
        )
        self.db.execute(stmt)
        self.db.commit()

    def touch_heartbeat(self, job_id: str) -> None:
        now = utcnow()
        stmt = (
            update(ProcessingJob)
            .where(ProcessingJob.id == job_id, ProcessingJob.status == JobStatus.PROCESSING.value)
            .values(heartbeat_at=now)
        )
        self.db.execute(stmt)
        self.db.commit()

    def is_cancel_requested(self, job_id: str) -> bool:
        stmt = select(ProcessingJob.cancel_requested).where(ProcessingJob.id == job_id)
        return bool(self.db.scalar(stmt))

    def scrub_sensitive_parameters(self, job_id: str, sensitive_keys: frozenset[str]) -> None:
        job = self.get_by_id(job_id)
        if job is None or not job.parameters_json:
            return
        updated = dict(job.parameters_json)
        changed = False
        for key in sensitive_keys:
            if key in updated and updated[key] != "***":
                updated[key] = "***"
                changed = True
        if changed:
            job.parameters_json = updated
            self.db.commit()

    def mark_completed(
        self,
        *,
        job_id: str,
        output_file_id: str,
        output_format: str,
        output_metadata: dict[str, Any] | None,
        retention_seconds: int,
    ) -> ProcessingJob | None:
        now = utcnow()
        stmt = (
            update(ProcessingJob)
            .where(ProcessingJob.id == job_id)
            .values(
                status=JobStatus.COMPLETED.value,
                output_file_id=output_file_id,
                output_format=output_format,
                output_metadata_json=output_metadata or {},
                progress_percent=100,
                progress_message="Completed",
                completed_at=now,
                heartbeat_at=now,
                expires_at=now + timedelta(seconds=retention_seconds),
            )
        )
        self.db.execute(stmt)
        self.db.commit()
        return self.get_by_id(job_id)

    def mark_failed(
        self,
        *,
        job_id: str,
        error_code: str,
        error_message: str,
        error_details: Any = None,
    ) -> ProcessingJob | None:
        now = utcnow()
        stmt = (
            update(ProcessingJob)
            .where(ProcessingJob.id == job_id)
            .values(
                status=JobStatus.FAILED.value,
                error_code=error_code,
                error_message=error_message,
                error_details_json=error_details,
                progress_message="Failed",
                completed_at=now,
                heartbeat_at=now,
            )
        )
        self.db.execute(stmt)
        self.db.commit()
        return self.get_by_id(job_id)

    def mark_cancelled(self, job_id: str, message: str = "Cancelled by user") -> ProcessingJob | None:
        now = utcnow()
        stmt = (
            update(ProcessingJob)
            .where(ProcessingJob.id == job_id)
            .values(
                status=JobStatus.CANCELLED.value,
                cancel_requested=True,
                progress_message=message,
                completed_at=now,
                heartbeat_at=now,
            )
        )
        self.db.execute(stmt)
        self.db.commit()
        return self.get_by_id(job_id)

    def request_cancel(self, job: ProcessingJob) -> tuple[ProcessingJob, bool]:
        """Cancel a QUEUED job immediately or flag a PROCESSING job for cancellation.

        Returns (updated_job, transitioned_now).
        """
        if job.status == JobStatus.QUEUED.value:
            now = utcnow()
            stmt = (
                update(ProcessingJob)
                .where(
                    ProcessingJob.id == job.id,
                    ProcessingJob.status == JobStatus.QUEUED.value,
                )
                .values(
                    status=JobStatus.CANCELLED.value,
                    cancel_requested=True,
                    progress_message="Cancelled before processing started",
                    completed_at=now,
                )
            )
            result = self.db.execute(stmt)
            self.db.commit()
            self.db.refresh(job)
            if result.rowcount:
                return job, True
            # Job might have transitioned to PROCESSING right before our update
        if job.status == JobStatus.PROCESSING.value:
            job.cancel_requested = True
            job.progress_message = "Cancellation requested"
            self.db.commit()
            self.db.refresh(job)
            return job, True
        return job, False

    def retry_failed_job(self, job: ProcessingJob) -> ProcessingJob | None:
        """Reset an eligible FAILED job back to QUEUED."""
        stmt = (
            update(ProcessingJob)
            .where(
                ProcessingJob.id == job.id,
                ProcessingJob.status == JobStatus.FAILED.value,
                ProcessingJob.attempt_count < ProcessingJob.max_attempts,
            )
            .values(
                status=JobStatus.QUEUED.value,
                worker_id=None,
                cancel_requested=False,
                progress_percent=0,
                progress_message="Re-queued for retry",
                error_code=None,
                error_message=None,
                error_details_json=None,
                started_at=None,
                heartbeat_at=None,
                completed_at=None,
            )
        )
        result = self.db.execute(stmt)
        self.db.commit()
        if not result.rowcount:
            return None
        self.db.refresh(job)
        return job

    def recover_stale_jobs(self, stale_timeout_seconds: int) -> tuple[int, int]:
        """Recover stale PROCESSING jobs whose worker heartbeat expired.

        Returns (requeued_count, failed_count).
        """
        now = utcnow()
        cutoff = now - timedelta(seconds=stale_timeout_seconds)
        stmt = select(ProcessingJob).where(
            ProcessingJob.status == JobStatus.PROCESSING.value,
            or_(
                ProcessingJob.heartbeat_at <= cutoff,
                and_(ProcessingJob.heartbeat_at.is_(None), ProcessingJob.started_at <= cutoff),
                and_(ProcessingJob.heartbeat_at.is_(None), ProcessingJob.started_at.is_(None)),
            ),
        )
        stale_jobs = list(self.db.scalars(stmt).all())
        requeued = 0
        failed = 0
        for job in stale_jobs:
            if job.cancel_requested:
                job.status = JobStatus.CANCELLED.value
                job.progress_message = "Cancelled during recovery"
                job.completed_at = now
            elif job.attempt_count < job.max_attempts:
                job.status = JobStatus.QUEUED.value
                job.worker_id = None
                job.started_at = None
                job.heartbeat_at = None
                job.progress_percent = 0
                job.progress_message = "Re-queued after worker interruption"
                requeued += 1
            else:
                job.status = JobStatus.FAILED.value
                job.error_code = "WORKER_ERROR"
                job.error_message = "Processing was interrupted and maximum retry attempts were exhausted."
                job.progress_message = "Worker interrupted"
                job.completed_at = now
                failed += 1
        if stale_jobs:
            self.db.commit()
        return requeued, failed

    def expire_finished_jobs(self, now: datetime | None = None) -> int:
        cutoff = now or utcnow()
        stmt = (
            update(ProcessingJob)
            .where(
                ProcessingJob.status == JobStatus.COMPLETED.value,
                ProcessingJob.expires_at.is_not(None),
                ProcessingJob.expires_at <= cutoff,
            )
            .values(status=JobStatus.EXPIRED.value)
        )
        result = self.db.execute(stmt)
        self.db.commit()
        return int(result.rowcount or 0)

    def upsert_worker_heartbeat(
        self,
        *,
        worker_id: str,
        hostname: str,
        pid: int,
        concurrency: int,
        status: str = "running",
    ) -> None:
        now = utcnow()
        record = self.db.get(WorkerHeartbeat, worker_id)
        if record is None:
            record = WorkerHeartbeat(
                worker_id=worker_id,
                hostname=hostname,
                pid=pid,
                concurrency=concurrency,
                status=status,
                started_at=now,
                last_heartbeat_at=now,
            )
            self.db.add(record)
        else:
            record.status = status
            record.concurrency = concurrency
            record.last_heartbeat_at = now
        self.db.commit()

    def list_active_workers(self, max_age_seconds: int = 30) -> list[WorkerHeartbeat]:
        cutoff = utcnow() - timedelta(seconds=max_age_seconds)
        stmt = select(WorkerHeartbeat).where(
            WorkerHeartbeat.status == "running",
            WorkerHeartbeat.last_heartbeat_at >= cutoff,
        )
        return list(self.db.scalars(stmt).all())
