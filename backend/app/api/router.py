"""Versioned API v1 router aggregation."""

from fastapi import APIRouter

from app.api.v1 import capabilities, downloads, files, health, jobs, uploads

api_v1_router = APIRouter()
api_v1_router.include_router(health.router)
api_v1_router.include_router(uploads.router)
api_v1_router.include_router(files.router)
api_v1_router.include_router(capabilities.router)
api_v1_router.include_router(jobs.router)
api_v1_router.include_router(downloads.router)
