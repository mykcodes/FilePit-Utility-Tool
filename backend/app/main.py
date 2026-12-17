"""FastAPI application factory, lifespan management, CORS, and OpenAPI configuration."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.router import api_v1_router
from app.config import Settings, get_settings
from app.core.constants import REQUEST_ID_HEADER, SESSION_HEADER_NAME
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging
from app.core.middleware import RequestContextMiddleware
from app.database.session import init_database
from app.dependencies import AppContainer, build_app_container

logger = logging.getLogger(__name__)


async def _periodic_cleanup_loop(container: AppContainer, interval_seconds: int) -> None:
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            await asyncio.to_thread(container.cleanup_service.run_cleanup)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Background API cleanup cycle failed: %s", exc)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure a FastAPI application instance."""
    resolved_settings = settings or get_settings()
    configure_logging(level=resolved_settings.log_level, log_format=resolved_settings.log_format)

    container = build_app_container(resolved_settings)

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        init_database(container.db_engine)
        container.recovery_service.recover_on_startup()
        cleanup_task = asyncio.create_task(
            _periodic_cleanup_loop(container, resolved_settings.cleanup_interval_seconds)
        )
        logger.info(
            "API server initialized env=%s storage=%s",
            resolved_settings.app_env,
            resolved_settings.storage_backend,
        )
        try:
            yield
        finally:
            cleanup_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await cleanup_task
            container.db_engine.dispose()

    application = FastAPI(
        title=resolved_settings.app_name,
        version=resolved_settings.app_version,
        description=(
            "Modular backend platform for file inspection, dynamic capability discovery, "
            "asynchronous document processing, and secure temporary storage."
        ),
        openapi_url=f"{resolved_settings.api_prefix}/openapi.json",
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=lifespan,
    )
    application.state.container = container

    application.add_middleware(
        RequestContextMiddleware,
        settings=resolved_settings,
        rate_limiter=container.rate_limiter,
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origin_list,
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", SESSION_HEADER_NAME, REQUEST_ID_HEADER],
        expose_headers=[SESSION_HEADER_NAME, REQUEST_ID_HEADER, "Content-Disposition"],
    )

    register_exception_handlers(application)
    application.include_router(api_v1_router, prefix=resolved_settings.api_prefix)
    return application


app = create_app()
