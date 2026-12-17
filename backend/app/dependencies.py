"""FastAPI dependency wiring, application container, and session authentication helpers."""

from __future__ import annotations

from collections.abc import Generator
from dataclasses import dataclass

from fastapi import Depends, Header, Request
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.core.constants import SESSION_HEADER_NAME
from app.core.exceptions import AuthenticationAppError, RateLimitAppError
from app.core.security import (
    InMemoryRateLimiter,
    generate_session_token,
    hash_session_token,
    is_valid_session_token_format,
)
from app.database.models.session import AnonymousSession
from app.database.repositories.session_repo import SessionRepository
from app.database.session import create_db_engine, create_session_factory
from app.engines.registry import EngineRegistry, create_default_registry
from app.services.capability_service import CapabilityService
from app.services.cleanup_service import CleanupService
from app.services.file_detection import FileDetectionService
from app.services.file_validation import FileValidationService
from app.services.job_service import JobService
from app.services.malware_scanner import BaseMalwareScanner, create_malware_scanner
from app.services.upload_service import UploadService
from app.storage.base import StorageBackend
from app.storage.factory import create_storage_backend
from app.workers.dispatcher import JobQueueDispatcher, create_queue_dispatcher
from app.workers.recovery import RecoveryService


@dataclass
class AppContainer:
    """Holds application-scoped singletons attached to FastAPI app.state."""

    settings: Settings
    db_engine: Engine
    session_factory: sessionmaker[Session]
    storage: StorageBackend
    registry: EngineRegistry
    dispatcher: JobQueueDispatcher
    rate_limiter: InMemoryRateLimiter
    detector: FileDetectionService
    validator: FileValidationService
    malware_scanner: BaseMalwareScanner
    upload_service: UploadService
    capability_service: CapabilityService
    job_service: JobService
    cleanup_service: CleanupService
    recovery_service: RecoveryService


def build_app_container(settings: Settings) -> AppContainer:
    """Construct all application singletons cleanly for runtime or isolated test execution."""
    db_engine = create_db_engine(settings)
    session_factory = create_session_factory(db_engine)
    storage = create_storage_backend(settings)
    registry = create_default_registry(settings)
    dispatcher = create_queue_dispatcher(settings)
    rate_limiter = InMemoryRateLimiter()
    detector = FileDetectionService(settings)
    validator = FileValidationService(settings)
    malware_scanner = create_malware_scanner(settings)
    upload_service = UploadService(
        settings=settings,
        storage=storage,
        detector=detector,
        validator=validator,
        malware_scanner=malware_scanner,
    )
    capability_service = CapabilityService(registry)
    job_service = JobService(settings=settings, registry=registry, dispatcher=dispatcher)
    cleanup_service = CleanupService(
        settings=settings,
        session_factory=session_factory,
        storage=storage,
    )
    recovery_service = RecoveryService(
        settings=settings,
        session_factory=session_factory,
        storage=storage,
    )
    return AppContainer(
        settings=settings,
        db_engine=db_engine,
        session_factory=session_factory,
        storage=storage,
        registry=registry,
        dispatcher=dispatcher,
        rate_limiter=rate_limiter,
        detector=detector,
        validator=validator,
        malware_scanner=malware_scanner,
        upload_service=upload_service,
        capability_service=capability_service,
        job_service=job_service,
        cleanup_service=cleanup_service,
        recovery_service=recovery_service,
    )


def get_container(request: Request) -> AppContainer:
    return request.app.state.container


def get_db(container: AppContainer = Depends(get_container)) -> Generator[Session, None, None]:
    session = container.session_factory()
    try:
        yield session
    finally:
        session.close()


def require_session(
    x_session_token: str | None = Header(default=None, alias=SESSION_HEADER_NAME),
    container: AppContainer = Depends(get_container),
    db: Session = Depends(get_db),
) -> AnonymousSession:
    """Authenticate caller via X-Session-Token and return active AnonymousSession."""
    if not is_valid_session_token_format(x_session_token):
        raise AuthenticationAppError(
            f"Missing or malformed {SESSION_HEADER_NAME} header."
        )
    assert x_session_token is not None
    secret = container.settings.session_secret_key or ""
    token_hash = hash_session_token(x_session_token.strip(), secret)
    session_record = SessionRepository(db).get_active_by_token_hash(token_hash)
    if session_record is None:
        raise AuthenticationAppError("Session token is invalid or has expired.")
    return session_record


def get_or_create_upload_session(
    x_session_token: str | None = Header(default=None, alias=SESSION_HEADER_NAME),
    container: AppContainer = Depends(get_container),
    db: Session = Depends(get_db),
) -> tuple[AnonymousSession, str | None]:
    """Validate provided session token or issue a fresh anonymous session on initial upload."""
    repo = SessionRepository(db)
    secret = container.settings.session_secret_key or ""

    if x_session_token is not None:
        if not is_valid_session_token_format(x_session_token):
            raise AuthenticationAppError("Provided session token is malformed.")
        token_hash = hash_session_token(x_session_token.strip(), secret)
        existing = repo.get_active_by_token_hash(token_hash)
        if existing is None:
            raise AuthenticationAppError("Provided session token is invalid or expired.")
        return existing, None

    raw_token = generate_session_token()
    token_hash = hash_session_token(raw_token, secret)
    created = repo.create_session(
        token_hash=token_hash,
        ttl_seconds=container.settings.session_ttl_seconds,
    )
    return created, raw_token


def enforce_route_rate_limit(
    *,
    request: Request,
    container: AppContainer,
    bucket: str,
    limit: int,
    identity: str,
) -> None:
    if not container.settings.rate_limit_enabled:
        return
    client_ip = request.client.host if request.client else "unknown"
    # Enforce per-IP cap first so unauthenticated/rotating session tokens cannot bypass route quotas.
    ip_allowed, ip_retry = container.rate_limiter.check_and_consume(
        f"{bucket}:ip:{client_ip}",
        limit=limit,
        window_seconds=60,
    )
    if not ip_allowed:
        raise RateLimitAppError(retry_after=ip_retry)

    if identity and identity != client_ip:
        sid_allowed, sid_retry = container.rate_limiter.check_and_consume(
            f"{bucket}:sid:{identity}",
            limit=limit,
            window_seconds=60,
        )
        if not sid_allowed:
            raise RateLimitAppError(retry_after=sid_retry)
