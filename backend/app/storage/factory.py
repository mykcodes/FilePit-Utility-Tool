"""Factory for instantiating the configured StorageBackend."""

from __future__ import annotations

from app.config import Settings
from app.core.exceptions import StorageAppError
from app.storage.base import StorageBackend
from app.storage.local import LocalStorageBackend
from app.storage.s3 import S3StorageBackend


def create_storage_backend(settings: Settings) -> StorageBackend:
    """Create the configured storage backend instance."""
    if settings.storage_backend == "local":
        return LocalStorageBackend(root_dir=settings.storage_dir)
    if settings.storage_backend == "s3":
        if not settings.s3_bucket:
            raise StorageAppError("S3_BUCKET must be configured when STORAGE_BACKEND=s3.")
        return S3StorageBackend(
            bucket=settings.s3_bucket,
            endpoint_url=settings.s3_endpoint_url,
            region=settings.s3_region,
            access_key_id=settings.s3_access_key_id,
            secret_access_key=settings.s3_secret_access_key,
            scratch_dir=settings.temp_work_dir,
        )
    raise StorageAppError(f"Unsupported storage backend: {settings.storage_backend}")
