"""Background processing job state machine persistence model."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, ForeignKey, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.constants import JobStatus
from app.database.base import Base, UTCDateTime, utcnow


class ProcessingJob(Base):
    """Persistent job tracking lifecycle, retries, heartbeats, and results."""

    __tablename__ = "processing_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    session_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("anonymous_sessions.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    user_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    input_file_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("stored_files.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    additional_file_ids_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    output_file_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("stored_files.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    engine_name: Mapped[str] = mapped_column(String(64), nullable=False)
    operation: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    output_format: Mapped[str] = mapped_column(String(32), nullable=False)
    parameters_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)

    status: Mapped[str] = mapped_column(
        String(20),
        default=JobStatus.QUEUED.value,
        index=True,
        nullable=False,
    )
    progress_percent: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    progress_message: Mapped[str | None] = mapped_column(String(255), nullable=True)

    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_details_json: Mapped[dict[str, Any] | list[Any] | None] = mapped_column(JSON, nullable=True)
    output_metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    worker_id: Mapped[str | None] = mapped_column(String(128), index=True, nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), index=True, nullable=True)
