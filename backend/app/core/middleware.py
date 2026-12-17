"""HTTP middleware for request tracing, security headers, and rate limiting."""

from __future__ import annotations

import logging
import time
import uuid

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

from app.config import Settings
from app.core.constants import ErrorCode, REQUEST_ID_HEADER
from app.core.exceptions import build_error_payload
from app.core.logging import request_id_ctx
from app.core.security import InMemoryRateLimiter

logger = logging.getLogger(__name__)


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Attach correlation IDs, security headers, and global sliding-window rate limits."""

    def __init__(self, app, settings: Settings, rate_limiter: InMemoryRateLimiter) -> None:
        super().__init__(app)
        self._settings = settings
        self._rate_limiter = rate_limiter

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        req_id = request.headers.get(REQUEST_ID_HEADER) or uuid.uuid4().hex
        token = request_id_ctx.set(req_id)
        started = time.perf_counter()

        try:
            if self._settings.rate_limit_enabled and request.url.path.startswith(self._settings.api_prefix):
                client_ip = request.client.host if request.client else "unknown"
                bucket_key = f"global:{client_ip}"
                allowed, retry_after = self._rate_limiter.check_and_consume(
                    bucket_key,
                    limit=self._settings.rate_limit_requests_per_minute,
                    window_seconds=60,
                )
                if not allowed:
                    return JSONResponse(
                        status_code=429,
                        content=build_error_payload(
                            ErrorCode.RATE_LIMIT_EXCEEDED,
                            "Rate limit exceeded. Please retry shortly.",
                            details={"retry_after_seconds": retry_after},
                        ),
                        headers={
                            "Retry-After": str(retry_after),
                            REQUEST_ID_HEADER: req_id,
                            "X-Content-Type-Options": "nosniff",
                        },
                    )

            response = await call_next(request)
        finally:
            request_id_ctx.reset(token)

        elapsed_ms = (time.perf_counter() - started) * 1000.0
        response.headers[REQUEST_ID_HEADER] = req_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith(self._settings.api_prefix):
            response.headers.setdefault("Cache-Control", "no-store")

        logger.info(
            "HTTP %s %s -> %s (%.1fms)",
            request.method,
            request.url.path,
            response.status_code,
            elapsed_ms,
        )
        return response
