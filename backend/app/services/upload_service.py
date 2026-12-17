"""Streaming upload handling, independent detection, validation, and secure storage persistence."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import UploadFile
from sqlalchemy.orm import Session

from app.config import Settings
from app.core.constants import ErrorCode, FileRole
from app.core.exceptions import FileRejectedError
from app.database.models.file import StoredFile
from app.database.repositories.file_repo import FileRepository
from app.services.file_detection import FileDetectionService
from app.services.file_validation import FileValidationService
from app.services.malware_scanner import BaseMalwareScanner, NoOpMalwareScanner
from app.storage.base import StorageBackend
from app.utils.naming import generate_storage_key

logger = logging.getLogger(__name__)
UPLOAD_CHUNK_SIZE = 64 * 1024  # 64 KiB


class UploadService:
    """Orchestrates safe upload ingestion into isolated temporary storage."""

    def __init__(
        self,
        *,
        settings: Settings,
        storage: StorageBackend,
        detector: FileDetectionService,
        validator: FileValidationService,
        malware_scanner: BaseMalwareScanner | None = None,
    ) -> None:
        self._settings = settings
        self._storage = storage
        self._detector = detector
        self._validator = validator
        self._malware_scanner = malware_scanner or NoOpMalwareScanner()

    async def ingest_upload(
        self,
        *,
        db: Session,
        session_id: str,
        upload_file: UploadFile,
        user_id: str | None = None,
    ) -> StoredFile:
        """Stream upload to isolated workdir, detect/validate bytes, and store under opaque key."""
        workdir = self._storage.create_isolated_workdir("upload")
        temp_path: Path = workdir / "incoming.bin"

        try:
            total_written = 0
            max_bytes = self._settings.max_upload_size_bytes
            with temp_path.open("wb") as out_handle:
                while chunk := await upload_file.read(UPLOAD_CHUNK_SIZE):
                    total_written += len(chunk)
                    if total_written > max_bytes:
                        raise FileRejectedError(
                            ErrorCode.FILE_TOO_LARGE,
                            f"Uploaded file exceeds maximum allowed size of {max_bytes} bytes.",
                            details={"max_upload_size_bytes": max_bytes},
                            status_code=413,
                        )
                    out_handle.write(chunk)

            if total_written == 0:
                raise FileRejectedError(ErrorCode.INVALID_FILE, "Uploaded file cannot be empty.")

            scan_result = self._malware_scanner.scan_file(temp_path)
            if not scan_result.clean:
                logger.warning(
                    "Malware screening rejected upload scanner=%s threat=%s",
                    scan_result.scanner_name,
                    scan_result.threat_name,
                )
                raise FileRejectedError(
                    ErrorCode.MALWARE_DETECTED,
                    "Uploaded file failed security screening and was rejected.",
                    details={
                        "scanner": scan_result.scanner_name,
                        "threat": scan_result.threat_name,
                    },
                    status_code=400,
                )

            detected = self._detector.detect(temp_path, upload_file.filename)
            self._validator.validate_detected_file(
                detected=detected,
                declared_mime=upload_file.content_type,
            )

            storage_key = generate_storage_key(
                "uploads",
                detected.detected_extension or detected.detected_format,
            )
            self._storage.put_file(temp_path, storage_key)

            repo = FileRepository(db)
            record = repo.create(
                session_id=session_id,
                user_id=user_id,
                role=FileRole.UPLOAD.value,
                storage_key=storage_key,
                original_filename=detected.original_filename,
                declared_mime=upload_file.content_type,
                detected_mime=detected.detected_mime,
                detected_format=detected.detected_format,
                detected_extension=detected.detected_extension,
                file_signature=detected.file_signature,
                category=detected.category.value,
                size_bytes=detected.size_bytes,
                sha256_hash=detected.sha256_hash,
                metadata_json=detected.metadata,
                is_supported=detected.is_supported,
                support_note=detected.support_note,
                retention_seconds=self._settings.upload_retention_seconds,
            )
            logger.info(
                "File uploaded file_id=%s format=%s size=%d supported=%s",
                record.id,
                record.detected_format,
                record.size_bytes,
                record.is_supported,
            )
            return record
        finally:
            await upload_file.close()
            self._storage.cleanup_workdir(workdir)
