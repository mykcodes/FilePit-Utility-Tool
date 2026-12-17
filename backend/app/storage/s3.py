"""S3 / Cloudflare R2 compatible storage adapter architecture (future cloud deployment)."""

from __future__ import annotations

from pathlib import Path
from typing import BinaryIO

from app.core.exceptions import StorageAppError
from app.storage.base import StorageBackend, StoredObjectInfo


class S3StorageBackend(StorageBackend):
    """Contract for future Amazon S3 and Cloudflare R2 object storage integration.

    Intended to be backed by ``boto3`` configured with ``endpoint_url`` (for Cloudflare R2
    ``https://<account_id>.r2.cloudflarestorage.com``), ``region_name="auto"``, bucket name,
    and IAM/R2 credentials via environment variables. Not enabled by default so local
    development requires zero cloud accounts or paid dependencies.
    """

    def __init__(
        self,
        *,
        bucket: str,
        endpoint_url: str | None = None,
        region: str = "auto",
        access_key_id: str | None = None,
        secret_access_key: str | None = None,
        scratch_dir: Path | None = None,
    ) -> None:
        self.bucket = bucket
        self.endpoint_url = endpoint_url
        self.region = region
        self.access_key_id = access_key_id
        self.secret_access_key = secret_access_key
        self.scratch_dir = scratch_dir

    def _not_implemented(self) -> StorageAppError:
        return StorageAppError(
            "S3/R2 storage adapter is architecturally stubbed for cloud deployment; "
            "configure STORAGE_BACKEND=local for local operation."
        )

    def put_file(self, source_path: Path, storage_key: str) -> StoredObjectInfo:
        raise self._not_implemented()

    def put_bytes(self, data: bytes, storage_key: str) -> StoredObjectInfo:
        raise self._not_implemented()

    def open_read(self, storage_key: str) -> BinaryIO:
        raise self._not_implemented()

    def materialize_to_path(self, storage_key: str, dest_path: Path) -> Path:
        raise self._not_implemented()

    def exists(self, storage_key: str) -> bool:
        raise self._not_implemented()

    def delete(self, storage_key: str) -> bool:
        raise self._not_implemented()

    def list_keys(self, prefix: str = "") -> list[str]:
        raise self._not_implemented()

    def create_isolated_workdir(self, work_id: str) -> Path:
        raise self._not_implemented()

    def cleanup_workdir(self, workdir: Path) -> None:
        raise self._not_implemented()

    def list_stale_workdirs(self, older_than_seconds: int) -> list[Path]:
        return []

    def health_check(self) -> bool:
        return False
