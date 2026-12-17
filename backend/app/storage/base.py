"""Provider-independent storage abstraction interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO


@dataclass(frozen=True, slots=True)
class StoredObjectInfo:
    """Metadata returned after storing an object."""

    storage_key: str
    size_bytes: int


class StorageBackend(ABC):
    """Abstract storage contract supporting local disk and future S3/R2 adapters."""

    @abstractmethod
    def put_file(self, source_path: Path, storage_key: str) -> StoredObjectInfo:
        """Persist a local file under storage_key."""

    @abstractmethod
    def put_bytes(self, data: bytes, storage_key: str) -> StoredObjectInfo:
        """Persist raw bytes under storage_key."""

    @abstractmethod
    def open_read(self, storage_key: str) -> BinaryIO:
        """Open a binary readable stream for storage_key."""

    @abstractmethod
    def materialize_to_path(self, storage_key: str, dest_path: Path) -> Path:
        """Ensure a local readable copy exists at dest_path for processing engines."""

    @abstractmethod
    def exists(self, storage_key: str) -> bool:
        """Check whether storage_key exists."""

    @abstractmethod
    def delete(self, storage_key: str) -> bool:
        """Delete storage_key if present; return True if deleted."""

    @abstractmethod
    def list_keys(self, prefix: str = "") -> list[str]:
        """List stored object keys optionally filtered by prefix."""

    @abstractmethod
    def create_isolated_workdir(self, work_id: str) -> Path:
        """Allocate an isolated temporary processing directory."""

    @abstractmethod
    def cleanup_workdir(self, workdir: Path) -> None:
        """Safely delete an isolated temporary processing directory."""

    @abstractmethod
    def list_stale_workdirs(self, older_than_seconds: int) -> list[Path]:
        """Return orphaned temporary work directories older than threshold."""

    @abstractmethod
    def health_check(self) -> bool:
        """Verify storage backend readiness and write/read access."""
