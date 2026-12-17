"""Pydantic schemas for processing job creation, status monitoring, and control."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class CreateJobRequest(BaseModel):
    input_file_id: str = Field(min_length=1, max_length=64)
    additional_file_ids: list[str] = Field(default_factory=list, max_length=50)
    operation: str = Field(min_length=1, max_length=64)
    parameters: dict[str, Any] = Field(default_factory=dict)


class JobInfo(BaseModel):
    job_id: str
    input_file_id: str
    additional_file_ids: list[str] = Field(default_factory=list)
    output_file_id: str | None = None
    download_url: str | None = None
    engine_name: str
    operation: str
    output_format: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    status: str
    progress_percent: int
    progress_message: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    error_details: Any = None
    output_metadata: dict[str, Any] | None = None
    attempt_count: int
    max_attempts: int
    cancel_requested: bool
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    expires_at: datetime | None = None


class JobListData(BaseModel):
    jobs: list[JobInfo]
    total_returned: int


class CreateBatchJobsRequest(BaseModel):
    jobs: list[CreateJobRequest] = Field(min_length=1, max_length=20)


class BatchJobsData(BaseModel):
    jobs: list[JobInfo]
    total_created: int
