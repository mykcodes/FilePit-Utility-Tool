"""Dedicated background worker runner with atomic claiming, isolated workdirs, and graceful shutdown."""

from __future__ import annotations

import concurrent.futures
import logging
import os
import signal
import socket
import threading
import time
import uuid
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings
from app.core.constants import ErrorCode, FileRole, JobStatus, SENSITIVE_PARAMETER_KEYS
from app.core.exceptions import AppError, ProcessingError
from app.core.logging import configure_logging, job_id_ctx
from app.core.secrets import unprotect_sensitive_parameters
from app.core.security import ensure_within_directory
from app.database.base import utcnow
from app.database.models.job import ProcessingJob
from app.database.repositories.file_repo import FileRepository
from app.database.repositories.job_repo import JobRepository
from app.database.session import create_db_engine, create_session_factory, init_database
from app.engines.base import EngineExecutionInput
from app.engines.registry import EngineRegistry, create_default_registry
from app.services.cleanup_service import CleanupService
from app.storage.base import StorageBackend
from app.storage.factory import create_storage_backend
from app.utils.file_hash import compute_sha256_file
from app.utils.mime import get_format_info
from app.utils.naming import extract_safe_extension, generate_storage_key
from app.workers.recovery import RecoveryService

logger = logging.getLogger(__name__)


class JobExecutionRunner:
    """Executes individual claimed processing jobs inside isolated temporary directories."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: sessionmaker[Session],
        storage: StorageBackend,
        registry: EngineRegistry,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._storage = storage
        self._registry = registry

    def process_next_job(self, worker_id: str = "inline-worker") -> ProcessingJob | None:
        """Claim and execute a single queued job synchronously (ideal for deterministic testing)."""
        with self._session_factory() as db:
            repo = JobRepository(db)
            claimed = repo.claim_next_queued_job(worker_id)
        if claimed is None:
            return None
        return self.execute_claimed_job(claimed.id)

    def execute_claimed_job(self, job_id: str) -> ProcessingJob | None:
        """Execute a job that is already in PROCESSING state."""
        ctx_token = job_id_ctx.set(job_id)
        workdir = self._storage.create_isolated_workdir(job_id)
        stop_heartbeat = threading.Event()
        heartbeat_thread: threading.Thread | None = None

        try:
            with self._session_factory() as db:
                job_repo = JobRepository(db)
                file_repo = FileRepository(db)
                job = job_repo.get_by_id(job_id)
                if job is None:
                    return None
                if job.cancel_requested:
                    return job_repo.mark_cancelled(job.id, "Cancelled before execution")

                primary_file = file_repo.get_by_id(job.input_file_id)
                if primary_file is not None and primary_file.session_id != job.session_id:
                    return job_repo.mark_failed(
                        job_id=job.id,
                        error_code=ErrorCode.FORBIDDEN.value,
                        error_message="Input file ownership verification failed.",
                    )
                if (
                    primary_file is None
                    or primary_file.deleted_at is not None
                    or primary_file.storage_purged
                    or primary_file.expires_at <= utcnow()
                ):
                    return job_repo.mark_failed(
                        job_id=job.id,
                        error_code=ErrorCode.FILE_NOT_FOUND.value,
                        error_message="Input file is missing or expired prior to processing.",
                    )

                additional_records = []
                for extra_id in job.additional_file_ids_json or []:
                    extra_rec = file_repo.get_by_id(extra_id)
                    if extra_rec is not None and extra_rec.session_id != job.session_id:
                        return job_repo.mark_failed(
                            job_id=job.id,
                            error_code=ErrorCode.FORBIDDEN.value,
                            error_message="Additional input file ownership verification failed.",
                        )
                    if (
                        extra_rec is None
                        or extra_rec.deleted_at is not None
                        or extra_rec.storage_purged
                        or extra_rec.expires_at <= utcnow()
                    ):
                        return job_repo.mark_failed(
                            job_id=job.id,
                            error_code=ErrorCode.FILE_NOT_FOUND.value,
                            error_message="One of the additional input files is missing or expired.",
                        )
                    additional_records.append(extra_rec)

                raw_params = dict(job.parameters_json or {})
                try:
                    decrypted_params = unprotect_sensitive_parameters(
                        raw_params,
                        settings=self._settings,
                        session_id=job.session_id,
                        operation=job.operation,
                    )
                finally:
                    job_repo.scrub_sensitive_parameters(job.id, SENSITIVE_PARAMETER_KEYS)

                job_snapshot = {
                    "id": job.id,
                    "session_id": job.session_id,
                    "user_id": job.user_id,
                    "operation": job.operation,
                    "parameters": decrypted_params,
                    "primary": (
                        primary_file.storage_key,
                        primary_file.original_filename,
                        primary_file.detected_format,
                        primary_file.detected_extension,
                    ),
                    "additional": [
                        (rec.storage_key, rec.original_filename, rec.detected_format, rec.detected_extension)
                        for rec in additional_records
                    ],
                }

            # Start background job heartbeat thread while processing runs
            heartbeat_thread = threading.Thread(
                target=self._heartbeat_loop,
                args=(job_id, stop_heartbeat),
                daemon=True,
                name=f"hb-{job_id[:8]}",
            )
            heartbeat_thread.start()

            inputs_dir = ensure_within_directory(workdir, workdir / "inputs")
            inputs_dir.mkdir(parents=True, exist_ok=True)
            primary_key, primary_name, primary_fmt, primary_ext = job_snapshot["primary"]
            primary_dest = ensure_within_directory(inputs_dir, inputs_dir / f"primary.{primary_ext or primary_fmt}")
            local_primary = self._storage.materialize_to_path(primary_key, primary_dest)

            local_additional: list[tuple[Path, str, str]] = []
            for idx, (ekey, ename, efmt, eext) in enumerate(job_snapshot["additional"], start=1):
                extra_dest = ensure_within_directory(inputs_dir, inputs_dir / f"extra_{idx}.{eext or efmt}")
                local_extra = self._storage.materialize_to_path(ekey, extra_dest)
                local_additional.append((local_extra, ename, efmt))

            _, engine = self._registry.get_operation_entry(job_snapshot["operation"])

            def _progress(pct: int, msg: str) -> None:
                with self._session_factory() as p_db:
                    JobRepository(p_db).update_progress(job_id, pct, msg)

            def _is_cancelled() -> bool:
                with self._session_factory() as c_db:
                    return JobRepository(c_db).is_cancel_requested(job_id)

            exec_input = EngineExecutionInput(
                job_id=job_id,
                operation=job_snapshot["operation"],
                primary_input_path=local_primary,
                primary_original_name=primary_name,
                primary_format=primary_fmt,
                workdir=workdir,
                parameters=job_snapshot["parameters"],
                additional_inputs=local_additional,
                progress_callback=_progress,
                cancel_check=_is_cancelled,
            )

            result = engine.execute(exec_input)

            # Check cooperative cancellation before committing result
            if _is_cancelled():
                with self._session_factory() as db:
                    return JobRepository(db).mark_cancelled(job_id, "Cancelled during processing")

            _progress(90, "Validating and persisting output artifact")
            resolved_output = ensure_within_directory(workdir, result.output_path)
            if not resolved_output.is_file():
                raise ProcessingError("Processing engine did not produce a valid output file inside the job workspace.")
            output_key = generate_storage_key("outputs", result.output_format)
            stored_info = self._storage.put_file(resolved_output, output_key)
            output_hash = compute_sha256_file(resolved_output)

            with self._session_factory() as db:
                file_repo = FileRepository(db)
                job_repo = JobRepository(db)

                fmt_info = get_format_info(result.output_format)
                output_category = fmt_info[1].value if fmt_info else "document"
                output_record = file_repo.create(
                    session_id=job_snapshot["session_id"],
                    user_id=job_snapshot["user_id"],
                    role=FileRole.OUTPUT.value,
                    storage_key=output_key,
                    original_filename=result.output_filename,
                    declared_mime=result.output_mime,
                    detected_mime=result.output_mime,
                    detected_format=result.output_format,
                    detected_extension=extract_safe_extension(result.output_filename) or result.output_format,
                    file_signature=f"Generated {result.output_format.upper()}",
                    category=output_category,
                    size_bytes=stored_info.size_bytes,
                    sha256_hash=output_hash,
                    metadata_json=result.metadata,
                    is_supported=True,
                    support_note=None,
                    retention_seconds=self._settings.output_retention_seconds,
                )

                completed_job = job_repo.mark_completed(
                    job_id=job_id,
                    output_file_id=output_record.id,
                    output_format=result.output_format,
                    output_metadata=result.metadata,
                    retention_seconds=self._settings.output_retention_seconds,
                )
                logger.info(
                    "Job completed operation=%s output_file_id=%s format=%s size=%d",
                    job_snapshot["operation"],
                    output_record.id,
                    result.output_format,
                    stored_info.size_bytes,
                )
                return completed_job

        except AppError as exc:
            logger.warning("Job failed with AppError code=%s message=%s", exc.code, exc.message)
            with self._session_factory() as db:
                return JobRepository(db).mark_failed(
                    job_id=job_id,
                    error_code=exc.code,
                    error_message=exc.message,
                    error_details=exc.details,
                )
        except Exception as exc:
            logger.exception("Unhandled worker error executing job", exc_info=exc)
            with self._session_factory() as db:
                return JobRepository(db).mark_failed(
                    job_id=job_id,
                    error_code=ErrorCode.WORKER_ERROR.value,
                    error_message="An unexpected processing error occurred while executing this job.",
                    error_details=None,
                )
        finally:
            stop_heartbeat.set()
            if heartbeat_thread is not None:
                heartbeat_thread.join(timeout=2.0)
            self._storage.cleanup_workdir(workdir)
            job_id_ctx.reset(ctx_token)

    def _heartbeat_loop(self, job_id: str, stop_event: threading.Event) -> None:
        interval = self._settings.worker_heartbeat_interval_seconds
        while not stop_event.wait(interval):
            try:
                with self._session_factory() as db:
                    JobRepository(db).touch_heartbeat(job_id)
            except Exception as exc:
                logger.debug("Heartbeat update skipped for job=%s: %s", job_id, exc)


class WorkerService:
    """Long-running multi-threaded worker process polling for queued jobs & running maintenance."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: sessionmaker[Session],
        storage: StorageBackend,
        registry: EngineRegistry,
        worker_id: str | None = None,
    ) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.storage = storage
        self.registry = registry
        self.worker_id = worker_id or f"worker-{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self.runner = JobExecutionRunner(
            settings=settings,
            session_factory=session_factory,
            storage=storage,
            registry=registry,
        )
        self.recovery = RecoveryService(
            settings=settings,
            session_factory=session_factory,
            storage=storage,
        )
        self.cleanup = CleanupService(
            settings=settings,
            session_factory=session_factory,
            storage=storage,
        )
        self._stop_event = threading.Event()

    def request_stop(self) -> None:
        self._stop_event.set()

    def _update_worker_heartbeat(self, status: str) -> None:
        try:
            with self.session_factory() as db:
                JobRepository(db).upsert_worker_heartbeat(
                    worker_id=self.worker_id,
                    hostname=socket.gethostname(),
                    pid=os.getpid(),
                    concurrency=self.settings.worker_concurrency,
                    status=status,
                )
        except Exception as exc:
            logger.warning("Failed updating worker heartbeat: %s", exc)

    def run_forever(self) -> None:
        """Start worker polling loop until stop is requested."""
        logger.info(
            "Starting worker_id=%s concurrency=%d poll=%.2fs",
            self.worker_id,
            self.settings.worker_concurrency,
            self.settings.worker_poll_interval_seconds,
        )
        self.recovery.recover_on_startup()
        self._update_worker_heartbeat("running")

        last_heartbeat = time.monotonic()
        last_cleanup = time.monotonic()
        active_futures: set[concurrent.futures.Future[ProcessingJob | None]] = set()

        with concurrent.futures.ThreadPoolExecutor(
            max_workers=self.settings.worker_concurrency,
            thread_name_prefix="util-worker",
        ) as executor:
            while not self._stop_event.is_set():
                # Reap completed futures
                done = {fut for fut in active_futures if fut.done()}
                for fut in done:
                    active_futures.discard(fut)
                    try:
                        fut.result()
                    except Exception as exc:
                        logger.error("Worker future raised unexpected error: %s", exc)

                now_mono = time.monotonic()
                if now_mono - last_heartbeat >= self.settings.worker_heartbeat_interval_seconds:
                    self._update_worker_heartbeat("running")
                    last_heartbeat = now_mono

                if now_mono - last_cleanup >= self.settings.cleanup_interval_seconds:
                    try:
                        self.recovery.recover_stale_jobs()
                        self.cleanup.run_cleanup()
                    except Exception as exc:
                        logger.warning("Periodic maintenance failed: %s", exc)
                    last_cleanup = now_mono

                # Fill available worker slots atomically
                claimed_any = False
                while len(active_futures) < self.settings.worker_concurrency and not self._stop_event.is_set():
                    with self.session_factory() as db:
                        claimed = JobRepository(db).claim_next_queued_job(self.worker_id)
                    if claimed is None:
                        break
                    claimed_any = True
                    future = executor.submit(self.runner.execute_claimed_job, claimed.id)
                    active_futures.add(future)

                if not claimed_any:
                    self._stop_event.wait(self.settings.worker_poll_interval_seconds)

            logger.info("Worker shutdown requested; waiting for %d active job(s)...", len(active_futures))
            self._update_worker_heartbeat("stopping")
            for fut in concurrent.futures.as_completed(active_futures):
                try:
                    fut.result()
                except Exception as exc:
                    logger.error("Error draining active worker future: %s", exc)

        self._update_worker_heartbeat("stopped")
        logger.info("Worker %s stopped cleanly.", self.worker_id)


def main() -> None:
    """CLI entrypoint: python -m app.workers.worker"""
    settings = get_settings()
    configure_logging(level=settings.log_level, log_format=settings.log_format)

    engine = create_db_engine(settings)
    init_database(engine)
    session_factory = create_session_factory(engine)
    storage = create_storage_backend(settings)
    registry = create_default_registry(settings)

    worker = WorkerService(
        settings=settings,
        session_factory=session_factory,
        storage=storage,
        registry=registry,
    )

    def _handle_signal(signum, _frame) -> None:
        logger.info("Received signal %s; initiating graceful worker shutdown.", signum)
        worker.request_stop()

    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_signal)

    worker.run_forever()


if __name__ == "__main__":
    main()
