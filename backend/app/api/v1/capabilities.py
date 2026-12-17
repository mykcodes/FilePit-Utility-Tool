"""Dynamic capability discovery endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.v1.files import get_owned_active_file
from app.database.models.session import AnonymousSession
from app.dependencies import AppContainer, get_container, get_db, require_session
from app.schemas.capability import AllCapabilitiesData, FileCapabilitiesData
from app.schemas.common import ApiResponse, ErrorResponse

router = APIRouter(tags=["Capabilities"])


@router.get(
    "/capabilities",
    response_model=ApiResponse[AllCapabilitiesData],
    summary="List all registered processing capabilities and live availability",
)
def list_capabilities(
    container: AppContainer = Depends(get_container),
) -> ApiResponse[AllCapabilitiesData]:
    return ApiResponse(data=container.capability_service.list_all_capabilities())


@router.get(
    "/files/{file_id}/capabilities",
    response_model=ApiResponse[FileCapabilitiesData],
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        410: {"model": ErrorResponse},
    },
    summary="Return dynamically resolved operations for an uploaded file",
)
def get_file_capabilities(
    file_id: str,
    session: AnonymousSession = Depends(require_session),
    container: AppContainer = Depends(get_container),
    db: Session = Depends(get_db),
) -> ApiResponse[FileCapabilitiesData]:
    record = get_owned_active_file(db=db, file_id=file_id, session=session)
    return ApiResponse(data=container.capability_service.get_capabilities_for_file(record))
