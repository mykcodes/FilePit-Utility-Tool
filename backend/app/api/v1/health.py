"""Health check and dependency readiness endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.database.base import utcnow
from app.database.repositories.job_repo import JobRepository
from app.database.session import check_database_health
from app.dependencies import AppContainer, get_container, get_db
from app.schemas.common import ApiResponse, DependencyStatus, HealthData

router = APIRouter(tags=["Health"])


@router.get(
    "/health",
    response_model=ApiResponse[HealthData],
    summary="Check service, storage, worker, and external dependency health",
)
def get_health(
    container: AppContainer = Depends(get_container),
    db: Session = Depends(get_db),
) -> ApiResponse[HealthData]:
    db_ok = check_database_health(container.db_engine)
    storage_ok = container.storage.health_check()
    active_workers = len(JobRepository(db).list_active_workers(max_age_seconds=30)) if db_ok else 0

    dep_map = container.registry.get_dependency_statuses()
    dep_items = [
        DependencyStatus(
            name=dep.name,
            available=dep.available,
            required_for=dep.required_for,
            details=dep.details,
            executable_found=dep.executable_found,
        )
        for dep in sorted(dep_map.values(), key=lambda d: d.name)
    ]

    overall_status = "healthy" if (db_ok and storage_ok) else "degraded"
    return ApiResponse(
        data=HealthData(
            status=overall_status,
            app_name=container.settings.app_name,
            version=container.settings.app_version,
            environment=container.settings.app_env,
            database_connected=db_ok,
            storage_healthy=storage_ok,
            active_workers=active_workers,
            dependencies=dep_items,
            checked_at=utcnow(),
        )
    )
