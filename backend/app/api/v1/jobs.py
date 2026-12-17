"""Background processing job submission, monitoring, cancellation, and retry endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.orm import Session

from app.database.models.session import AnonymousSession
from app.dependencies import (
    AppContainer,
    enforce_route_rate_limit,
    get_container,
    get_db,
    require_session,
)
from app.schemas.common import ApiResponse, ErrorResponse
from app.schemas.job import (
    BatchJobsData,
    CreateBatchJobsRequest,
    CreateJobRequest,
    JobInfo,
    JobListData,
)

router = APIRouter(tags=["Jobs"])


@router.post(
    "/jobs",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[JobInfo],
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        410: {"model": ErrorResponse},
        422: {"model": ErrorResponse},
        429: {"model": ErrorResponse},
        503: {"model": ErrorResponse},
    },
    summary="Submit a background file processing job",
)
def create_job(
    request: Request,
    payload: CreateJobRequest,
    session: AnonymousSession = Depends(require_session),
    container: AppContainer = Depends(get_container),
    db: Session = Depends(get_db),
) -> ApiResponse[JobInfo]:
    enforce_route_rate_limit(
        request=request,
        container=container,
        bucket="jobs",
        limit=container.settings.rate_limit_jobs_per_minute,
        identity=session.id,
    )
    job = container.job_service.create_job(db=db, session_id=session.id, payload=payload)
    return ApiResponse(data=container.job_service.to_schema(job))


@router.post(
    "/jobs/batch",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[BatchJobsData],
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        410: {"model": ErrorResponse},
        422: {"model": ErrorResponse},
        429: {"model": ErrorResponse},
        503: {"model": ErrorResponse},
    },
    summary="Submit a batch of background processing jobs atomically",
)
def create_batch_jobs(
    request: Request,
    payload: CreateBatchJobsRequest,
    session: AnonymousSession = Depends(require_session),
    container: AppContainer = Depends(get_container),
    db: Session = Depends(get_db),
) -> ApiResponse[BatchJobsData]:
    for _ in payload.jobs:
        enforce_route_rate_limit(
            request=request,
            container=container,
            bucket="jobs",
            limit=container.settings.rate_limit_jobs_per_minute,
            identity=session.id,
        )
    jobs = container.job_service.create_batch_jobs(
        db=db,
        session_id=session.id,
        payloads=payload.jobs,
    )
    items = [container.job_service.to_schema(j) for j in jobs]
    return ApiResponse(data=BatchJobsData(jobs=items, total_created=len(items)))


@router.get(
    "/jobs",
    response_model=ApiResponse[JobListData],
    responses={401: {"model": ErrorResponse}},
    summary="List processing jobs owned by the current session",
)
def list_jobs(
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AnonymousSession = Depends(require_session),
    container: AppContainer = Depends(get_container),
    db: Session = Depends(get_db),
) -> ApiResponse[JobListData]:
    jobs = container.job_service.list_jobs(
        db=db,
        session_id=session.id,
        status=status_filter,
        limit=limit,
        offset=offset,
    )
    items = [container.job_service.to_schema(j) for j in jobs]
    return ApiResponse(data=JobListData(jobs=items, total_returned=len(items)))


@router.get(
    "/jobs/{job_id}",
    response_model=ApiResponse[JobInfo],
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
    },
    summary="Retrieve job progress, status, and output metadata",
)
def get_job(
    job_id: str,
    session: AnonymousSession = Depends(require_session),
    container: AppContainer = Depends(get_container),
    db: Session = Depends(get_db),
) -> ApiResponse[JobInfo]:
    job = container.job_service.get_job(db=db, job_id=job_id, session_id=session.id)
    return ApiResponse(data=container.job_service.to_schema(job))


@router.post(
    "/jobs/{job_id}/cancel",
    response_model=ApiResponse[JobInfo],
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        409: {"model": ErrorResponse},
    },
    summary="Cancel an eligible queued or running job",
)
def cancel_job(
    job_id: str,
    session: AnonymousSession = Depends(require_session),
    container: AppContainer = Depends(get_container),
    db: Session = Depends(get_db),
) -> ApiResponse[JobInfo]:
    job = container.job_service.cancel_job(db=db, job_id=job_id, session_id=session.id)
    return ApiResponse(data=container.job_service.to_schema(job))


@router.post(
    "/jobs/{job_id}/retry",
    response_model=ApiResponse[JobInfo],
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        409: {"model": ErrorResponse},
        410: {"model": ErrorResponse},
    },
    summary="Retry an eligible failed job",
)
def retry_job(
    job_id: str,
    session: AnonymousSession = Depends(require_session),
    container: AppContainer = Depends(get_container),
    db: Session = Depends(get_db),
) -> ApiResponse[JobInfo]:
    job = container.job_service.retry_job(db=db, job_id=job_id, session_id=session.id)
    return ApiResponse(data=container.job_service.to_schema(job))
