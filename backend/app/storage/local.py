"""Local filesystem storage backend with path traversal containment and atomic writes."""

from __future__ import annotations

import gc
import logging
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import BinaryIO

from app.core.exceptions import StorageAppError
from app.core.security import ensure_within_directory
from app.storage.base import StorageBackend, StoredObjectInfo

logger = logging.getLogger(__name__)


class LocalStorageBackend(StorageBackend):
    """Local temporary file storage adapter using opaque UUID keys."""

    def __init__(self, root_dir: Path) -> None:
        self.root_dir = root_dir.resolve()
        self.uploads_dir = self.root_dir / "uploads"
        self.outputs_dir = self.root_dir / "outputs"
        self.tmp_dir = self.root_dir / "tmp"
        for directory in (self.root_dir, self.uploads_dir, self.outputs_dir, self.tmp_dir):
            directory.mkdir(parents=True, exist_ok=True)

    def _resolve_key_path(self, storage_key: str) -> Path:
        clean_key = storage_key.replace("\\", "/").lstrip("/")
        if not clean_key or ".." in Path(clean_key).parts or "\x00" in clean_key:
            raise StorageAppError("Invalid storage key.")
        candidate = self.root_dir / clean_key
        return ensure_within_directory(self.root_dir, candidate)

    def put_file(self, source_path: Path, storage_key: str) -> StoredObjectInfo:
        dest = self._resolve_key_path(storage_key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        temp_dest = dest.with_name(f".{dest.name}.{uuid.uuid4().hex}.part")
        try:
            shutil.copyfile(source_path, temp_dest)
            os.replace(temp_dest, dest)
            size = dest.stat().st_size
            return StoredObjectInfo(storage_key=storage_key, size_bytes=size)
        except OSError as exc:
            if temp_dest.exists():
                temp_dest.unlink(missing_ok=True)
            raise StorageAppError("Failed to persist file in local storage.") from exc

    def put_bytes(self, data: bytes, storage_key: str) -> StoredObjectInfo:
        dest = self._resolve_key_path(storage_key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        temp_dest = dest.with_name(f".{dest.name}.{uuid.uuid4().hex}.part")
        try:
            temp_dest.write_bytes(data)
            os.replace(temp_dest, dest)
            return StoredObjectInfo(storage_key=storage_key, size_bytes=len(data))
        except OSError as exc:
            if temp_dest.exists():
                temp_dest.unlink(missing_ok=True)
            raise StorageAppError("Failed to write bytes to local storage.") from exc

    def open_read(self, storage_key: str) -> BinaryIO:
        target = self._resolve_key_path(storage_key)
        if not target.is_file():
            raise StorageAppError("Requested stored object is missing.")
        try:
            return target.open("rb")
        except OSError as exc:
            raise StorageAppError("Failed to open stored object for reading.") from exc

    def materialize_to_path(self, storage_key: str, dest_path: Path) -> Path:
        source = self._resolve_key_path(storage_key)
        if not source.is_file():
            raise StorageAppError("Requested input file is missing from storage.")
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest_path)
        return dest_path

    def exists(self, storage_key: str) -> bool:
        try:
            target = self._resolve_key_path(storage_key)
            return target.is_file()
        except StorageAppError:
            return False

    def delete(self, storage_key: str) -> bool:
        try:
            target = self._resolve_key_path(storage_key)
            if target.is_file():
                target.unlink()
                return True
            return False
        except OSError as exc:
            raise StorageAppError("Failed to delete stored object.") from exc

    def list_keys(self, prefix: str = "") -> list[str]:
        keys: list[str] = []
        clean_prefix = prefix.strip("/")
        for folder in (self.uploads_dir, self.outputs_dir):
            if not folder.exists():
                continue
            for item in folder.rglob("*"):
                if item.is_file() and not item.name.startswith("."):
                    rel = item.relative_to(self.root_dir).as_posix()
                    if not clean_prefix or rel.startswith(clean_prefix):
                        keys.append(rel)
        return keys

    def create_isolated_workdir(self, work_id: str) -> Path:
        safe_id = "".join(ch for ch in work_id if ch.isalnum() or ch in "-_") or uuid.uuid4().hex
        workdir = ensure_within_directory(self.tmp_dir, self.tmp_dir / f"work_{safe_id}_{uuid.uuid4().hex[:8]}")
        workdir.mkdir(parents=True, exist_ok=True)
        return workdir

    def cleanup_workdir(self, workdir: Path) -> None:
        resolved = ensure_within_directory(self.tmp_dir, workdir)
        if not resolved.exists():
            return
        try:
            shutil.rmtree(resolved)
        except PermissionError:
            gc.collect()
            try:
                shutil.rmtree(resolved)
            except OSError as exc:
                logger.warning("Deferred cleanup for workdir %s: %s", resolved.name, exc)
        except OSError as exc:
            logger.warning("Failed removing workdir %s: %s", resolved.name, exc)

    def list_stale_workdirs(self, older_than_seconds: int) -> list[Path]:
        cutoff = time.time() - older_than_seconds
        stale: list[Path] = []
        if not self.tmp_dir.exists():
            return stale
        for child in self.tmp_dir.iterdir():
            if child.is_dir():
                try:
                    if child.stat().st_mtime <= cutoff:
                        stale.append(child)
                except OSError:
                    continue
        return stale

    def health_check(self) -> bool:
        try:
            probe = self.tmp_dir / f".health_{uuid.uuid4().hex}.tmp"
            probe.write_bytes(b"ok")
            probe.unlink(missing_ok=True)
            return True
        except OSError:
            return False
