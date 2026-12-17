"""File upload endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, Request, Response, UploadFile, status
from sqlalchemy.orm import Session

from app.core.constants import SESSION_HEADER_NAME
from app.database.models.session import AnonymousSession
from app.dependencies import (
    AppContainer,
    enforce_route_rate_limit,
    get_container,
    get_db,
    get_or_create_upload_session,
)
from app.schemas.common import ApiResponse, ErrorResponse
from app.schemas.file import FileMetadataInfo, UploadFileData

router = APIRouter(tags=["Uploads"])


def to_file_metadata_schema(record) -> FileMetadataInfo:
    return FileMetadataInfo(
        file_id=record.id,
        original_filename=record.original_filename,
        detected_extension=record.detected_extension,
        detected_mime=record.detected_mime,
        detected_format=record.detected_format,
        declared_mime=record.declared_mime,
        file_signature=record.file_signature,
        category=record.category,
        size_bytes=record.size_bytes,
        sha256_hash=record.sha256_hash,
        metadata=record.metadata_json or {},
        is_supported=record.is_supported,
        support_note=record.support_note,
        created_at=record.created_at,
        expires_at=record.expires_at,
    )


@router.post(
    "/uploads",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[UploadFileData],
    responses={
        400: {"model": ErrorResponse},
        401: {"model": ErrorResponse},
        413: {"model": ErrorResponse},
        422: {"model": ErrorResponse},
        429: {"model": ErrorResponse},
    },
    summary="Upload, inspect, and validate a file",
)
async def upload_file(
    request: Request,
    response: Response,
    file: UploadFile = File(...),
    session_ctx: tuple[AnonymousSession, str | None] = Depends(get_or_create_upload_session),
    container: AppContainer = Depends(get_container),
    db: Session = Depends(get_db),
) -> ApiResponse[UploadFileData]:
    session_record, issued_token = session_ctx
    enforce_route_rate_limit(
        request=request,
        container=container,
        bucket="upload",
        limit=container.settings.rate_limit_upload_per_minute,
        identity=session_record.id,
    )

    stored = await container.upload_service.ingest_upload(
        db=db,
        session_id=session_record.id,
        upload_file=file,
        user_id=session_record.user_id,
    )
    caps = container.capability_service.get_capabilities_for_file(stored)

    if issued_token is not None:
        response.headers[SESSION_HEADER_NAME] = issued_token

    return ApiResponse(
        data=UploadFileData(
            session_token=issued_token,
            file=to_file_metadata_schema(stored),
            available_operations=caps.available_operations,
            unavailable_operations=caps.unavailable_operations,
        )
    )
