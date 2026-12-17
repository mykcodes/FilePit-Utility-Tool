"""Pydantic schemas for file upload, inspection, and deletion endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.schemas.capability import CapabilityItem


class FileMetadataInfo(BaseModel):
    file_id: str
    original_filename: str
    detected_extension: str
    detected_mime: str
    detected_format: str
    declared_mime: str | None = None
    file_signature: str | None = None
    category: str
    size_bytes: int
    sha256_hash: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    is_supported: bool
    support_note: str | None = None
    created_at: datetime
    expires_at: datetime


class UploadFileData(BaseModel):
    session_token: str | None = Field(
        default=None,
        description="Returned when a new anonymous session is initialized; include in X-Session-Token header.",
    )
    file: FileMetadataInfo
    available_operations: list[CapabilityItem]
    unavailable_operations: list[CapabilityItem] = Field(default_factory=list)


class FileDetailData(BaseModel):
    file: FileMetadataInfo
    available_operations: list[CapabilityItem]
    unavailable_operations: list[CapabilityItem] = Field(default_factory=list)


class DeleteFileData(BaseModel):
    file_id: str
    deleted: bool
    message: str
