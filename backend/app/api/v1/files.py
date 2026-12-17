"""Uploaded file inspection, listing, and deletion endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.v1.uploads import to_file_metadata_schema
from app.core.constants import ErrorCode
from app.core.exceptions import (
    AuthorizationAppError,
    ConflictAppError,
    ExpiredResourceError,
    NotFoundAppError,
)
from app.database.base import utcnow
from app.database.models.file import StoredFile
from app.database.models.session import AnonymousSession
from app.database.repositories.file_repo import FileRepository
from app.dependencies import AppContainer, get_container, get_db, require_session
from app.schemas.common import ApiResponse, ErrorResponse
from app.schemas.file import DeleteFileData, FileDetailData, FileMetadataInfo

router = APIRouter(tags=["Files"])


def get_owned_active_file(
    *,
    db: Session,
    file_id: str,
    session: AnonymousSession,
) -> StoredFile:
    record = FileRepository(db).get_by_id(file_id)
    if record is None:
        raise NotFoundAppError(ErrorCode.FILE_NOT_FOUND, f"File '{file_id}' was not found.")
    if record.session_id != session.id:
        raise AuthorizationAppError("You do not have permission to access this file.")
    if record.expires_at <= utcnow():
        raise ExpiredResourceError("This file has expired and is no longer available.")
    if record.deleted_at is not None or record.storage_purged:
        raise NotFoundAppError(ErrorCode.FILE_NOT_FOUND, f"File '{file_id}' has been deleted.")
    return record


@router.get(
    "/files",
    response_model=ApiResponse[list[FileMetadataInfo]],
    responses={401: {"model": ErrorResponse}},
    summary="List active files owned by the current session",
)
def list_session_files(
    role: str | None = Query(default=None, pattern="^(upload|output)$"),
    session: AnonymousSession = Depends(require_session),
    db: Session = Depends(get_db),
) -> ApiResponse[list[FileMetadataInfo]]:
    records = FileRepository(db).list_by_session(session_id=session.id, role=role)
    return ApiResponse(data=[to_file_metadata_schema(rec) for rec in records])


@router.get(
    "/files/{file_id}",
    response_model=ApiResponse[FileDetailData],
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        410: {"model": ErrorResponse},
    },
    summary="Retrieve detected metadata and available operations for a file",
)
def get_file_detail(
    file_id: str,
    session: AnonymousSession = Depends(require_session),
    container: AppContainer = Depends(get_container),
    db: Session = Depends(get_db),
) -> ApiResponse[FileDetailData]:
    record = get_owned_active_file(db=db, file_id=file_id, session=session)
    caps = container.capability_service.get_capabilities_for_file(record)
    return ApiResponse(
        data=FileDetailData(
            file=to_file_metadata_schema(record),
            available_operations=caps.available_operations,
            unavailable_operations=caps.unavailable_operations,
        )
    )


@router.delete(
    "/files/{file_id}",
    response_model=ApiResponse[DeleteFileData],
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        409: {"model": ErrorResponse},
        410: {"model": ErrorResponse},
    },
    summary="Explicitly delete an owned file and purge temporary storage",
)
def delete_file(
    file_id: str,
    session: AnonymousSession = Depends(require_session),
    container: AppContainer = Depends(get_container),
    db: Session = Depends(get_db),
) -> ApiResponse[DeleteFileData]:
    repo = FileRepository(db)
    record = get_owned_active_file(db=db, file_id=file_id, session=session)

    if repo.is_file_in_active_use(record.id):
        raise ConflictAppError(
            ErrorCode.INVALID_JOB_STATE,
            "File is currently being used by a queued or running job. Cancel the job before deleting.",
        )

    container.storage.delete(record.storage_key)
    repo.mark_storage_purged(record, deleted_at=utcnow())

    return ApiResponse(
        data=DeleteFileData(
            file_id=record.id,
            deleted=True,
            message="File and associated temporary storage removed.",
        )
    )
