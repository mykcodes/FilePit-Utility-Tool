"""Business service coordinating job creation, ownership enforcement, cancellation, and retries."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.config import Settings
from app.core.constants import (
    AvailabilityStatus,
    ErrorCode,
    JobStatus,
    SENSITIVE_PARAMETER_KEYS,
)
from app.core.secrets import has_scrubbed_sensitive_parameters, protect_sensitive_parameters
from app.core.exceptions import (
    AuthorizationAppError,
    ConflictAppError,
    ExpiredResourceError,
    InvalidParametersError,
    MissingDependencyError,
    NotFoundAppError,
    UnsupportedConversionError,
)
from app.database.base import utcnow
from app.database.models.file import StoredFile
from app.database.models.job import ProcessingJob
from app.database.repositories.file_repo import FileRepository
from app.database.repositories.job_repo import JobRepository
from app.engines.registry import EngineRegistry
from app.schemas.job import CreateJobRequest, JobInfo
from app.workers.dispatcher import JobQueueDispatcher


class JobService:
    """Validates job creation requests, ownership, and lifecycle transitions."""

    def __init__(
        self,
        *,
        settings: Settings,
        registry: EngineRegistry,
        dispatcher: JobQueueDispatcher,
    ) -> None:
        self._settings = settings
        self._registry = registry
        self._dispatcher = dispatcher

    def _load_owned_active_file(self, db: Session, file_id: str, session_id: str) -> StoredFile:
        record = FileRepository(db).get_by_id(file_id)
        if record is None:
            raise NotFoundAppError(ErrorCode.FILE_NOT_FOUND, f"File '{file_id}' was not found.")
        if record.session_id != session_id:
            raise AuthorizationAppError("You do not own the requested file.")
        if record.expires_at <= utcnow():
            raise ExpiredResourceError("This file has expired and is no longer available.")
        if record.deleted_at is not None or record.storage_purged:
            raise NotFoundAppError(ErrorCode.FILE_NOT_FOUND, f"File '{file_id}' has been deleted.")
        return record

    def _load_owned_job(self, db: Session, job_id: str, session_id: str) -> ProcessingJob:
        job = JobRepository(db).get_by_id(job_id)
        if job is None:
            raise NotFoundAppError(ErrorCode.JOB_NOT_FOUND, f"Job '{job_id}' was not found.")
        if job.session_id != session_id:
            raise AuthorizationAppError("You do not have permission to access this job.")
        return job

    def to_schema(self, job: ProcessingJob) -> JobInfo:
        download_url = None
        if job.status == JobStatus.COMPLETED.value and job.output_file_id:
            download_url = f"{self._settings.api_prefix}/downloads/{job.output_file_id}"
        redacted_params = {
            k: ("***" if k in SENSITIVE_PARAMETER_KEYS else v)
            for k, v in (job.parameters_json or {}).items()
        }
        return JobInfo(
            job_id=job.id,
            input_file_id=job.input_file_id,
            additional_file_ids=list(job.additional_file_ids_json or []),
            output_file_id=job.output_file_id,
            download_url=download_url,
            engine_name=job.engine_name,
            operation=job.operation,
            output_format=job.output_format,
            parameters=redacted_params,
            status=job.status,
            progress_percent=job.progress_percent,
            progress_message=job.progress_message,
            error_code=job.error_code,
            error_message=job.error_message,
            error_details=job.error_details_json,
            output_metadata=job.output_metadata_json,
            attempt_count=job.attempt_count,
            max_attempts=job.max_attempts,
            cancel_requested=job.cancel_requested,
            created_at=job.created_at,
            started_at=job.started_at,
            completed_at=job.completed_at,
            expires_at=job.expires_at,
        )

    def _prepare_job_spec(
        self,
        *,
        db: Session,
        session_id: str,
        payload: CreateJobRequest,
    ) -> dict[str, object]:
        primary_file = self._load_owned_active_file(db, payload.input_file_id, session_id)
        if not primary_file.is_supported:
            raise UnsupportedConversionError(
                primary_file.support_note
                or f"Files of type '{primary_file.detected_format}' cannot be processed."
            )

        spec, engine = self._registry.get_operation_entry(payload.operation)
        if primary_file.detected_format not in spec.input_formats:
            raise UnsupportedConversionError(
                f"Operation '{payload.operation}' is not valid for format '{primary_file.detected_format}'.",
                details={
                    "operation": payload.operation,
                    "input_format": primary_file.detected_format,
                    "accepted_formats": list(spec.input_formats),
                },
            )

        is_encrypted_pdf = (
            primary_file.detected_format == "pdf"
            and bool((primary_file.metadata_json or {}).get("encrypted"))
        )
        if is_encrypted_pdf and payload.operation != "pdf_decrypt":
            raise UnsupportedConversionError(
                "This PDF is password-protected. Decrypt it with 'pdf_decrypt' before running other operations."
            )
        if not is_encrypted_pdf and payload.operation == "pdf_decrypt":
            raise InvalidParametersError("This PDF is not password-protected; decryption is not required.")

        resolved = self._registry.resolve_operation(spec, input_format=primary_file.detected_format)
        if resolved.availability_status == AvailabilityStatus.PLANNED:
            raise UnsupportedConversionError(
                f"Operation '{payload.operation}' is planned for a future phase and is not active yet."
            )
        if resolved.availability_status == AvailabilityStatus.UNAVAILABLE:
            missing_list = list(resolved.missing_dependencies)
            raise MissingDependencyError(
                f"Operation '{payload.operation}' requires missing system dependency: {', '.join(missing_list)}.",
                details={"missing_dependencies": missing_list},
            )

        additional_ids = [fid for fid in payload.additional_file_ids if fid]
        if additional_ids and not spec.supports_multiple_inputs:
            raise InvalidParametersError(
                f"Operation '{payload.operation}' accepts only a single input file."
            )

        for extra_id in additional_ids:
            extra_file = self._load_owned_active_file(db, extra_id, session_id)
            extra_encrypted = (
                extra_file.detected_format == "pdf"
                and bool((extra_file.metadata_json or {}).get("encrypted"))
            )
            if not extra_file.is_supported or extra_encrypted or extra_file.detected_format not in spec.input_formats:
                raise UnsupportedConversionError(
                    f"Additional file '{extra_file.original_filename}' ({extra_file.detected_format}) "
                    f"is not compatible with '{payload.operation}'."
                )

        normalized_params = engine.validate_parameters(
            operation=payload.operation,
            parameters=payload.parameters,
            input_metadata=primary_file.metadata_json,
            additional_input_count=len(additional_ids),
        )

        if spec.output_format == "same_as_input":
            output_format = primary_file.detected_format
        elif "output_format" in normalized_params and isinstance(normalized_params["output_format"], str):
            output_format = normalized_params["output_format"]
        else:
            output_format = spec.output_format
        protected_params = protect_sensitive_parameters(
            normalized_params,
            settings=self._settings,
            session_id=session_id,
            operation=spec.operation,
        )
        return {
            "session_id": session_id,
            "user_id": primary_file.user_id,
            "input_file_id": primary_file.id,
            "additional_file_ids": additional_ids,
            "engine_name": spec.engine,
            "operation": spec.operation,
            "output_format": output_format,
            "parameters": protected_params,
        }

    def create_job(
        self,
        *,
        db: Session,
        session_id: str,
        payload: CreateJobRequest,
    ) -> ProcessingJob:
        prepared = self._prepare_job_spec(db=db, session_id=session_id, payload=payload)
        return self._dispatcher.enqueue(db=db, **prepared)

    def create_batch_jobs(
        self,
        *,
        db: Session,
        session_id: str,
        payloads: list[CreateJobRequest],
    ) -> list[ProcessingJob]:
        # Validate every item before enqueuing any so batch failures are clean and atomic
        prepared_list = [
            self._prepare_job_spec(db=db, session_id=session_id, payload=item)
            for item in payloads
        ]
        return [self._dispatcher.enqueue(db=db, **prepared) for prepared in prepared_list]

    def get_job(self, *, db: Session, job_id: str, session_id: str) -> ProcessingJob:
        return self._load_owned_job(db, job_id, session_id)

    def list_jobs(
        self,
        *,
        db: Session,
        session_id: str,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ProcessingJob]:
        return JobRepository(db).list_by_session(
            session_id=session_id,
            status=status,
            limit=limit,
            offset=offset,
        )

    def cancel_job(self, *, db: Session, job_id: str, session_id: str) -> ProcessingJob:
        job = self._load_owned_job(db, job_id, session_id)
        updated, ok = JobRepository(db).request_cancel(job)
        if not ok:
            raise ConflictAppError(
                ErrorCode.INVALID_JOB_STATE,
                f"Cannot cancel job in '{updated.status}' state.",
                details={"status": updated.status},
            )
        return updated

    def retry_job(self, *, db: Session, job_id: str, session_id: str) -> ProcessingJob:
        job = self._load_owned_job(db, job_id, session_id)
        if job.status != JobStatus.FAILED.value:
            raise ConflictAppError(
                ErrorCode.INVALID_JOB_STATE,
                f"Only FAILED jobs can be retried (current status: '{job.status}').",
                details={"status": job.status},
            )
        if job.attempt_count >= job.max_attempts:
            raise ConflictAppError(
                ErrorCode.INVALID_JOB_STATE,
                "Maximum retry attempts have been reached for this job.",
                details={"attempt_count": job.attempt_count, "max_attempts": job.max_attempts},
            )
        if has_scrubbed_sensitive_parameters(job.parameters_json):
            raise ConflictAppError(
                ErrorCode.INVALID_JOB_STATE,
                "Jobs with scrubbed credentials cannot be retried; submit a new job.",
            )

        # Ensure input file(s) are still present & unexpired before re-queuing
        self._load_owned_active_file(db, job.input_file_id, session_id)
        for extra_id in job.additional_file_ids_json or []:
            self._load_owned_active_file(db, extra_id, session_id)

        retried = JobRepository(db).retry_failed_job(job)
        if retried is None:
            raise ConflictAppError(
                ErrorCode.INVALID_JOB_STATE,
                "Job could not be transitioned back to QUEUED.",
            )
        return retried
