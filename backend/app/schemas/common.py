"""Common API response envelopes and health schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class ErrorBody(BaseModel):
    code: str
    message: str
    details: Any = None


class ErrorResponse(BaseModel):
    success: bool = False
    error: ErrorBody


class ApiResponse(BaseModel, Generic[T]):
    success: bool = True
    data: T


class DependencyStatus(BaseModel):
    name: str
    available: bool
    required_for: list[str]
    details: str | None = None
    executable_found: bool = False


class HealthData(BaseModel):
    status: str = Field(description="healthy | degraded")
    app_name: str
    version: str
    environment: str
    database_connected: bool
    storage_healthy: bool
    active_workers: int
    dependencies: list[DependencyStatus]
    checked_at: datetime
