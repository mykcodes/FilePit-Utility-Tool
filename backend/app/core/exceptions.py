"""Structured domain exceptions and FastAPI error handlers."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.core.constants import ErrorCode

logger = logging.getLogger(__name__)


class AppError(Exception):
    """Base application error serialized into canonical API error payloads."""

    def __init__(
        self,
        code: ErrorCode | str,
        message: str,
        status_code: int = status.HTTP_400_BAD_REQUEST,
        details: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = str(code)
        self.message = message
        self.status_code = status_code
        self.details = details
        self.headers = headers


class ValidationAppError(AppError):
    def __init__(self, message: str, details: Any = None, code: ErrorCode = ErrorCode.VALIDATION_ERROR) -> None:
        super().__init__(code=code, message=message, status_code=status.HTTP_400_BAD_REQUEST, details=details)


class FileRejectedError(AppError):
    def __init__(
        self,
        code: ErrorCode,
        message: str,
        details: Any = None,
        status_code: int = status.HTTP_400_BAD_REQUEST,
    ) -> None:
        super().__init__(code=code, message=message, status_code=status_code, details=details)


class UnsupportedConversionError(AppError):
    def __init__(self, message: str = "This conversion is not currently supported.", details: Any = None) -> None:
        super().__init__(
            code=ErrorCode.UNSUPPORTED_CONVERSION,
            message=message,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            details=details,
        )


class MissingDependencyError(AppError):
    def __init__(self, message: str, details: Any = None) -> None:
        super().__init__(
            code=ErrorCode.MISSING_DEPENDENCY,
            message=message,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            details=details,
        )


class InvalidParametersError(AppError):
    def __init__(self, message: str, details: Any = None) -> None:
        super().__init__(
            code=ErrorCode.INVALID_PARAMETERS,
            message=message,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            details=details,
        )


class ProcessingError(AppError):
    def __init__(
        self,
        message: str,
        code: ErrorCode = ErrorCode.PROCESSING_FAILED,
        details: Any = None,
    ) -> None:
        super().__init__(
            code=code,
            message=message,
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            details=details,
        )


class ProcessingTimeoutError(ProcessingError):
    def __init__(self, message: str = "Processing timed out.", details: Any = None) -> None:
        super().__init__(message=message, code=ErrorCode.PROCESSING_TIMEOUT, details=details)


class NotFoundAppError(AppError):
    def __init__(self, code: ErrorCode, message: str, details: Any = None) -> None:
        super().__init__(code=code, message=message, status_code=status.HTTP_404_NOT_FOUND, details=details)


class AuthenticationAppError(AppError):
    def __init__(self, message: str = "A valid session token is required.", details: Any = None) -> None:
        super().__init__(
            code=ErrorCode.UNAUTHORIZED,
            message=message,
            status_code=status.HTTP_401_UNAUTHORIZED,
            details=details,
        )


class AuthorizationAppError(AppError):
    def __init__(self, message: str = "You do not have permission to access this resource.", details: Any = None) -> None:
        super().__init__(
            code=ErrorCode.FORBIDDEN,
            message=message,
            status_code=status.HTTP_403_FORBIDDEN,
            details=details,
        )


class ExpiredResourceError(AppError):
    def __init__(self, message: str = "This resource has expired and is no longer available.", details: Any = None) -> None:
        super().__init__(
            code=ErrorCode.EXPIRED_RESOURCE,
            message=message,
            status_code=status.HTTP_410_GONE,
            details=details,
        )


class ConflictAppError(AppError):
    def __init__(self, code: ErrorCode, message: str, details: Any = None) -> None:
        super().__init__(code=code, message=message, status_code=status.HTTP_409_CONFLICT, details=details)


class RateLimitAppError(AppError):
    def __init__(self, message: str = "Rate limit exceeded. Please retry shortly.", retry_after: int = 60) -> None:
        super().__init__(
            code=ErrorCode.RATE_LIMIT_EXCEEDED,
            message=message,
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            details={"retry_after_seconds": retry_after},
            headers={"Retry-After": str(retry_after)},
        )


class StorageAppError(AppError):
    def __init__(self, message: str = "Storage subsystem error.", details: Any = None) -> None:
        super().__init__(
            code=ErrorCode.STORAGE_ERROR,
            message=message,
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            details=details,
        )


def build_error_payload(code: str, message: str, details: Any = None) -> dict[str, Any]:
    """Return canonical error envelope."""
    return {
        "success": False,
        "error": {
            "code": code,
            "message": message,
            "details": details,
        },
    }


def register_exception_handlers(app: FastAPI) -> None:
    """Register global FastAPI exception handlers ensuring safe, uniform error responses."""

    @app.exception_handler(AppError)
    async def handle_app_error(_: Request, exc: AppError) -> JSONResponse:
        logger.warning(
            "Application error handled: code=%s status=%s message=%s",
            exc.code,
            exc.status_code,
            exc.message,
        )
        return JSONResponse(
            status_code=exc.status_code,
            content=build_error_payload(exc.code, exc.message, exc.details),
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        sanitized_errors = [
            {
                "loc": [str(part) for part in err.get("loc", [])],
                "msg": err.get("msg", "Invalid value"),
                "type": err.get("type", "value_error"),
            }
            for err in exc.errors()
        ]
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=build_error_payload(
                ErrorCode.VALIDATION_ERROR,
                "Request validation failed.",
                details=sanitized_errors,
            ),
        )

    @app.exception_handler(HTTPException)
    async def handle_http_exception(_: Request, exc: HTTPException) -> JSONResponse:
        code = ErrorCode.VALIDATION_ERROR
        if exc.status_code == status.HTTP_404_NOT_FOUND:
            code = ErrorCode.NOT_FOUND
        elif exc.status_code == status.HTTP_401_UNAUTHORIZED:
            code = ErrorCode.UNAUTHORIZED
        elif exc.status_code == status.HTTP_403_FORBIDDEN:
            code = ErrorCode.FORBIDDEN
        return JSONResponse(
            status_code=exc.status_code,
            content=build_error_payload(code, str(exc.detail)),
            headers=exc.headers,
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled internal error on %s %s", request.method, request.url.path, exc_info=exc)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=build_error_payload(
                ErrorCode.INTERNAL_ERROR,
                "An unexpected internal error occurred.",
                details=None,
            ),
        )
