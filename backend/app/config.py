"""Centralized application configuration driven by environment variables."""

from __future__ import annotations

import os
import secrets
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = BACKEND_DIR.parent


class Settings(BaseSettings):
    """Typed runtime settings loaded from environment variables and .env files."""

    model_config = SettingsConfigDict(
        env_file=(str(BACKEND_DIR / ".env"), str(PROJECT_ROOT / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application
    app_name: str = "Universal Digital Utility Workspace"
    app_version: str = "0.1.0"
    app_env: Literal["development", "test", "staging", "production"] = "development"
    debug: bool = False

    # API
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    api_prefix: str = "/api/v1"
    cors_origins: str = (
        "http://localhost:3000,http://127.0.0.1:3000,"
        "http://localhost:5173,http://127.0.0.1:5173"
    )

    # Database
    database_url: str = f"sqlite:///{(PROJECT_ROOT / 'storage' / 'utility_workspace.db').as_posix()}"
    database_echo: bool = False

    # Storage
    storage_backend: Literal["local", "s3"] = "local"
    storage_dir: Path = PROJECT_ROOT / "storage"
    s3_endpoint_url: str | None = None
    s3_bucket: str | None = None
    s3_region: str = "auto"
    s3_access_key_id: str | None = None
    s3_secret_access_key: str | None = None

    # Upload & Security Limits
    max_upload_size_bytes: int = Field(default=50 * 1024 * 1024, ge=1024)
    max_archive_uncompressed_bytes: int = Field(default=200 * 1024 * 1024, ge=1024)
    max_archive_entries: int = Field(default=2000, ge=10)
    max_compression_ratio: int = Field(default=100, ge=5)
    max_pdf_pages_render: int = Field(default=100, ge=1)
    max_merge_files: int = Field(default=20, ge=2)
    max_image_pixels: int = Field(default=50_000_000, ge=10_000)
    max_image_dimension: int = Field(default=16_384, ge=64)
    max_media_duration_seconds: int = Field(default=600, ge=1, le=86_400)
    max_media_dimension: int = Field(default=3840, ge=64, le=8192)
    max_video_bitrate_kbps: int = Field(default=20_000, ge=64, le=100_000)
    max_audio_bitrate_kbps: int = Field(default=512, ge=32, le=1411)
    max_gif_duration_seconds: int = Field(default=30, ge=1, le=120)
    max_media_merge_files: int = Field(default=10, ge=2, le=20)
    max_video_extract_frames: int = Field(default=30, ge=1, le=120)

    # Retention & Cleanup
    upload_retention_seconds: int = Field(default=3600, ge=1)
    output_retention_seconds: int = Field(default=3600, ge=1)
    failed_temp_retention_seconds: int = Field(default=300, ge=1)
    cleanup_interval_seconds: int = Field(default=300, ge=5)
    cleanup_on_startup: bool = True

    # Background Worker & Queue
    queue_backend: Literal["database", "redis"] = "database"
    worker_concurrency: int = Field(default=2, ge=1, le=32)
    worker_poll_interval_seconds: float = Field(default=1.0, ge=0.1, le=60.0)
    worker_heartbeat_interval_seconds: float = Field(default=5.0, ge=1.0, le=60.0)
    job_stale_timeout_seconds: int = Field(default=600, ge=10)
    job_max_retries: int = Field(default=2, ge=0, le=10)
    processing_timeout_seconds: int = Field(default=120, ge=5, le=3600)

    # External Tool Discovery Overrides
    libreoffice_path: str | None = None
    ffmpeg_path: str | None = None
    ffprobe_path: str | None = None

    # Session & Security
    session_secret_key: str | None = None
    job_secret_encryption_key: str | None = None
    session_ttl_seconds: int = Field(default=86400, ge=60)
    rate_limit_enabled: bool = True
    rate_limit_requests_per_minute: int = Field(default=120, ge=1)
    rate_limit_upload_per_minute: int = Field(default=30, ge=1)
    rate_limit_jobs_per_minute: int = Field(default=30, ge=1)

    # Pre-Ingestion Malware Screening Hook
    malware_scanner_backend: Literal["disabled", "clamav", "command"] = "disabled"
    clamav_host: str = "127.0.0.1"
    clamav_port: int = Field(default=3310, ge=1, le=65535)
    malware_scanner_command: str | None = None
    malware_scan_timeout_seconds: int = Field(default=30, ge=1, le=300)
    malware_scan_fail_closed: bool = True

    # Logging
    log_level: str = "INFO"
    log_format: Literal["console", "json"] = "console"

    @field_validator("storage_dir", mode="before")
    @classmethod
    def _resolve_storage_dir(cls, value: str | Path) -> Path:
        path = Path(value)
        if not path.is_absolute():
            path = (BACKEND_DIR / path).resolve()
        return path

    @field_validator("database_url", mode="before")
    @classmethod
    def _resolve_sqlite_url(cls, value: str) -> str:
        prefix = "sqlite:///"
        if isinstance(value, str) and value.startswith(prefix) and not value.startswith("sqlite:///:memory:"):
            raw_path = value[len(prefix) :]
            # Handle relative paths deterministically from BACKEND_DIR
            path_obj = Path(raw_path)
            if not path_obj.is_absolute():
                resolved = (BACKEND_DIR / path_obj).resolve()
                return f"sqlite:///{resolved.as_posix()}"
        return value

    @field_validator(
        "libreoffice_path",
        "ffmpeg_path",
        "ffprobe_path",
        "session_secret_key",
        "job_secret_encryption_key",
        "malware_scanner_command",
        mode="before",
    )
    @classmethod
    def _blank_to_none(cls, value: str | None) -> str | None:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _validate_security_defaults(self) -> "Settings":
        if not self.session_secret_key:
            if self.app_env in {"staging", "production"}:
                raise ValueError(
                    "SESSION_SECRET_KEY must be explicitly configured in staging/production environments."
                )
            if self.app_env == "development":
                secret_file = self.storage_dir / ".dev_session_secret"
                self.storage_dir.mkdir(parents=True, exist_ok=True)
                if secret_file.exists():
                    loaded = secret_file.read_text(encoding="utf-8").strip()
                    if loaded:
                        object.__setattr__(self, "session_secret_key", loaded)
                        return self
                generated = secrets.token_urlsafe(48)
                try:
                    fd = os.open(secret_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    try:
                        os.write(fd, generated.encode("utf-8"))
                    finally:
                        os.close(fd)
                    object.__setattr__(self, "session_secret_key", generated)
                except FileExistsError:
                    loaded = secret_file.read_text(encoding="utf-8").strip() or generated
                    object.__setattr__(self, "session_secret_key", loaded)
                return self
            # Ephemeral cryptographically strong key for isolated test runs when unset (never hardcoded).
            object.__setattr__(self, "session_secret_key", secrets.token_urlsafe(48))
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        """Parse comma-separated CORS origins."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite:")

    @property
    def temp_work_dir(self) -> Path:
        return self.storage_dir / "tmp"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings singleton."""
    return Settings()
