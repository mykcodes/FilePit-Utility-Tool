"""Repository for StoredFile persistence, ownership queries, and safe expiration lookups."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.constants import ACTIVE_JOB_STATUSES
from app.database.base import utcnow
from app.database.models.file import StoredFile
from app.database.models.job import ProcessingJob


class FileRepository:
    """Data-access layer for StoredFile records."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def create(
        self,
        *,
        session_id: str,
        role: str,
        storage_key: str,
        original_filename: str,
        declared_mime: str | None,
        detected_mime: str,
        detected_format: str,
        detected_extension: str,
        file_signature: str | None,
        category: str,
        size_bytes: int,
        sha256_hash: str,
        metadata_json: dict[str, Any],
        is_supported: bool,
        support_note: str | None,
        retention_seconds: int,
        user_id: str | None = None,
    ) -> StoredFile:
        now = utcnow()
        record = StoredFile(
            session_id=session_id,
            user_id=user_id,
            role=role,
            storage_key=storage_key,
            original_filename=original_filename,
            declared_mime=declared_mime,
            detected_mime=detected_mime,
            detected_format=detected_format,
            detected_extension=detected_extension,
            file_signature=file_signature,
            category=category,
            size_bytes=size_bytes,
            sha256_hash=sha256_hash,
            metadata_json=metadata_json,
            is_supported=is_supported,
            support_note=support_note,
            created_at=now,
            expires_at=now + timedelta(seconds=retention_seconds),
        )
        self.db.add(record)
        self.db.commit()
        self.db.refresh(record)
        return record

    def get_by_id(self, file_id: str) -> StoredFile | None:
        return self.db.get(StoredFile, file_id)

    def list_by_session(self, session_id: str, role: str | None = None) -> list[StoredFile]:
        now = utcnow()
        stmt = (
            select(StoredFile)
            .where(
                StoredFile.session_id == session_id,
                StoredFile.deleted_at.is_(None),
                StoredFile.expires_at > now,
            )
            .order_by(StoredFile.created_at.desc())
        )
        if role is not None:
            stmt = stmt.where(StoredFile.role == role)
        return list(self.db.scalars(stmt).all())

    def get_active_protected_file_ids(self) -> set[str]:
        """Return all file IDs currently referenced by QUEUED or PROCESSING jobs."""
        active_statuses = [s.value for s in ACTIVE_JOB_STATUSES]
        stmt = select(
            ProcessingJob.input_file_id,
            ProcessingJob.output_file_id,
            ProcessingJob.additional_file_ids_json,
        ).where(ProcessingJob.status.in_(active_statuses))

        protected: set[str] = set()
        for input_id, output_id, additional_ids in self.db.execute(stmt).all():
            if input_id:
                protected.add(input_id)
            if output_id:
                protected.add(output_id)
            if additional_ids:
                protected.update(str(fid) for fid in additional_ids)
        return protected

    def is_file_in_active_use(self, file_id: str) -> bool:
        return file_id in self.get_active_protected_file_ids()

    def mark_deleted(self, file_record: StoredFile, deleted_at: datetime | None = None) -> StoredFile:
        file_record.deleted_at = deleted_at or utcnow()
        self.db.commit()
        self.db.refresh(file_record)
        return file_record

    def list_expired_for_cleanup(self, now: datetime | None = None) -> list[StoredFile]:
        """Return expired or soft-deleted records not yet purged and not protected by active jobs."""
        cutoff = now or utcnow()
        protected_ids = self.get_active_protected_file_ids()
        stmt = select(StoredFile).where(
            StoredFile.storage_purged.is_(False),
            or_(
                StoredFile.expires_at <= cutoff,
                StoredFile.deleted_at.is_not(None),
            ),
        )
        candidates = list(self.db.scalars(stmt).all())
        return [f for f in candidates if f.id not in protected_ids]

    def mark_storage_purged(self, file_record: StoredFile, deleted_at: datetime | None = None) -> None:
        if file_record.deleted_at is None:
            file_record.deleted_at = deleted_at or utcnow()
        file_record.storage_purged = True
        self.db.commit()

    def list_active_storage_keys(self) -> set[str]:
        stmt = select(StoredFile.storage_key).where(StoredFile.storage_purged.is_(False))
        return set(self.db.scalars(stmt).all())
