"""Authorized file download endpoint with safe Content-Disposition headers."""

from __future__ import annotations

from collections.abc import Iterator

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.v1.files import get_owned_active_file
from app.core.constants import ErrorCode
from app.core.exceptions import NotFoundAppError
from app.database.models.session import AnonymousSession
from app.dependencies import AppContainer, get_container, get_db, require_session
from app.schemas.common import ErrorResponse
from app.utils.naming import build_content_disposition

router = APIRouter(tags=["Downloads"])

STREAM_CHUNK_SIZE = 64 * 1024


def _stream_storage_object(container: AppContainer, storage_key: str) -> Iterator[bytes]:
    with container.storage.open_read(storage_key) as stream:
        while chunk := stream.read(STREAM_CHUNK_SIZE):
            yield chunk


@router.get(
    "/downloads/{file_id}",
    responses={
        200: {"content": {"application/octet-stream": {}}},
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        410: {"model": ErrorResponse},
    },
    summary="Securely download an owned uploaded or processed file",
)
def download_file(
    file_id: str,
    session: AnonymousSession = Depends(require_session),
    container: AppContainer = Depends(get_container),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    record = get_owned_active_file(db=db, file_id=file_id, session=session)
    if not container.storage.exists(record.storage_key):
        raise NotFoundAppError(
            ErrorCode.FILE_NOT_FOUND,
            "The requested file is no longer present in temporary storage.",
        )

    headers = {
        "Content-Disposition": build_content_disposition(record.original_filename),
        "Content-Length": str(record.size_bytes),
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    }
    return StreamingResponse(
        content=_stream_storage_object(container, record.storage_key),
        media_type=record.detected_mime,
        headers=headers,
    )
