"""Security primitives: session tokens, path containment, zip-bomb checks, rate limiting."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
import zipfile
from collections import defaultdict, deque
from pathlib import Path, PurePosixPath

from app.core.constants import ErrorCode
from app.core.exceptions import FileRejectedError, StorageAppError


def generate_session_token() -> str:
    """Generate a high-entropy URL-safe anonymous session token."""
    return secrets.token_urlsafe(32)


def hash_session_token(token: str, secret_key: str) -> str:
    """Compute keyed HMAC-SHA256 digest so raw session tokens are never persisted in DB."""
    return hmac.new(
        secret_key.encode("utf-8"),
        token.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def is_valid_session_token_format(token: str | None) -> bool:
    """Check basic structural validity of a candidate bearer/session token."""
    if not token or not isinstance(token, str):
        return False
    stripped = token.strip()
    return 24 <= len(stripped) <= 256 and all(
        ch.isalnum() or ch in "-_" for ch in stripped
    )


def ensure_within_directory(base_dir: Path, target_path: Path) -> Path:
    """Verify target_path resolves strictly inside base_dir to prevent path traversal."""
    resolved_base = base_dir.resolve()
    resolved_target = target_path.resolve()
    if resolved_target == resolved_base or not resolved_target.is_relative_to(resolved_base):
        raise StorageAppError("Attempted storage path traversal outside permitted directory.")
    return resolved_target


def validate_zip_archive_safety(
    zip_path: Path,
    *,
    max_entries: int,
    max_uncompressed_bytes: int,
    max_compression_ratio: int,
    allow_encrypted: bool = False,
) -> list[zipfile.ZipInfo]:
    """Validate ZIP/OOXML container metadata before reading entries to mitigate zip bombs & zip slip."""
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            infos = zf.infolist()
    except zipfile.BadZipFile as exc:
        raise FileRejectedError(
            code=ErrorCode.CORRUPTED_FILE,
            message="The uploaded container file is malformed or corrupted.",
        ) from exc

    if len(infos) > max_entries:
        raise FileRejectedError(
            code=ErrorCode.ARCHIVE_UNSAFE,
            message="Archive contains too many entries to process safely.",
            details={"entry_count": len(infos), "max_entries": max_entries},
        )

    total_uncompressed = 0
    for info in infos:
        entry_name = info.filename
        if "\x00" in entry_name or entry_name.startswith(("/", "\\")):
            raise FileRejectedError(
                code=ErrorCode.ARCHIVE_UNSAFE,
                message="Archive contains unsafe absolute or null-byte entry paths.",
            )
        if ":" in entry_name.split("/")[0]:
            raise FileRejectedError(
                code=ErrorCode.ARCHIVE_UNSAFE,
                message="Archive contains unsafe drive-qualified entry paths.",
            )
        normalized = entry_name.replace("\\", "/")
        parts = PurePosixPath(normalized).parts
        if ".." in parts:
            raise FileRejectedError(
                code=ErrorCode.ARCHIVE_UNSAFE,
                message="Archive contains unsafe directory traversal entry paths.",
            )

        if not allow_encrypted and (info.flag_bits & 0x1):
            raise FileRejectedError(
                code=ErrorCode.INVALID_FILE,
                message="Encrypted or password-protected archive files are not supported.",
            )

        if info.file_size < 0 or info.compress_size < 0:
            raise FileRejectedError(
                code=ErrorCode.ARCHIVE_UNSAFE,
                message="Archive entry contains invalid size metadata.",
            )

        total_uncompressed += info.file_size
        if total_uncompressed > max_uncompressed_bytes:
            raise FileRejectedError(
                code=ErrorCode.ARCHIVE_UNSAFE,
                message="Archive uncompressed size exceeds configured safety limit.",
                details={
                    "max_uncompressed_bytes": max_uncompressed_bytes,
                },
            )

        if info.file_size > 1024 * 1024:
            ratio = info.file_size / max(info.compress_size, 1)
            if ratio > max_compression_ratio:
                raise FileRejectedError(
                    code=ErrorCode.ARCHIVE_UNSAFE,
                    message="Archive entry exhibits an unsafe compression ratio.",
                )

    return infos


class InMemoryRateLimiter:
    """Bounded, thread-safe sliding-window rate limiter (replaceable with Redis in distributed deployments)."""

    def __init__(self, *, max_buckets: int = 10_000, sweep_interval: int = 256) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}
        self._bucket_expiry: dict[str, float] = {}
        self._max_buckets = max(1, max_buckets)
        self._sweep_interval = max(1, sweep_interval)
        self._check_count = 0

    def _prune_stale_unlocked(self, now: float) -> None:
        stale_keys = [k for k, exp in self._bucket_expiry.items() if exp <= now]
        for k in stale_keys:
            self._buckets.pop(k, None)
            self._bucket_expiry.pop(k, None)

    def check_and_consume(self, key: str, limit: int, window_seconds: int = 60) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds)."""
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            self._check_count += 1
            if self._check_count % self._sweep_interval == 0:
                self._prune_stale_unlocked(now)

            entries = self._buckets.get(key)
            if entries is None:
                if len(self._buckets) >= self._max_buckets:
                    self._prune_stale_unlocked(now)
                if len(self._buckets) >= self._max_buckets and self._bucket_expiry:
                    oldest_key = min(self._bucket_expiry, key=self._bucket_expiry.get)
                    self._buckets.pop(oldest_key, None)
                    self._bucket_expiry.pop(oldest_key, None)
                entries = deque()
                self._buckets[key] = entries

            while entries and entries[0] <= cutoff:
                entries.popleft()
            if len(entries) >= limit:
                retry_after = max(1, int(window_seconds - (now - entries[0])) + 1)
                self._bucket_expiry[key] = entries[-1] + window_seconds
                return False, retry_after
            entries.append(now)
            self._bucket_expiry[key] = now + window_seconds
            return True, 0

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()
            self._bucket_expiry.clear()
            self._check_count = 0
