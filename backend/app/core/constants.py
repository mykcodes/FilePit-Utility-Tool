"""Core domain constants, enumerations, and canonical error/format definitions."""

from __future__ import annotations

from enum import StrEnum


class FileCategory(StrEnum):
    DOCUMENT = "document"
    IMAGE = "image"
    AUDIO = "audio"
    VIDEO = "video"
    ARCHIVE = "archive"
    UNKNOWN = "unknown"


class FileRole(StrEnum):
    UPLOAD = "upload"
    OUTPUT = "output"


class JobStatus(StrEnum):
    QUEUED = "QUEUED"
    PROCESSING = "PROCESSING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"


TERMINAL_JOB_STATUSES = frozenset({
    JobStatus.COMPLETED,
    JobStatus.FAILED,
    JobStatus.CANCELLED,
    JobStatus.EXPIRED,
})

ACTIVE_JOB_STATUSES = frozenset({
    JobStatus.QUEUED,
    JobStatus.PROCESSING,
})


class AvailabilityStatus(StrEnum):
    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"
    PLANNED = "planned"


class PremiumTier(StrEnum):
    FREE = "free"
    PRO = "pro"
    ENTERPRISE = "enterprise"


class ErrorCode(StrEnum):
    VALIDATION_ERROR = "VALIDATION_ERROR"
    INVALID_FILE = "INVALID_FILE"
    CORRUPTED_FILE = "CORRUPTED_FILE"
    EXTENSION_MISMATCH = "EXTENSION_MISMATCH"
    MIME_MISMATCH = "MIME_MISMATCH"
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    MALWARE_DETECTED = "MALWARE_DETECTED"
    MALWARE_SCANNER_UNAVAILABLE = "MALWARE_SCANNER_UNAVAILABLE"
    UNSUPPORTED_FORMAT = "UNSUPPORTED_FORMAT"
    UNSUPPORTED_CONVERSION = "UNSUPPORTED_CONVERSION"
    MISSING_DEPENDENCY = "MISSING_DEPENDENCY"
    INVALID_PARAMETERS = "INVALID_PARAMETERS"
    PROCESSING_FAILED = "PROCESSING_FAILED"
    PROCESSING_TIMEOUT = "PROCESSING_TIMEOUT"
    WORKER_ERROR = "WORKER_ERROR"
    STORAGE_ERROR = "STORAGE_ERROR"
    NOT_FOUND = "NOT_FOUND"
    FILE_NOT_FOUND = "FILE_NOT_FOUND"
    JOB_NOT_FOUND = "JOB_NOT_FOUND"
    UNAUTHORIZED = "UNAUTHORIZED"
    FORBIDDEN = "FORBIDDEN"
    EXPIRED_RESOURCE = "EXPIRED_RESOURCE"
    INVALID_JOB_STATE = "INVALID_JOB_STATE"
    RATE_LIMIT_EXCEEDED = "RATE_LIMIT_EXCEEDED"
    ARCHIVE_UNSAFE = "ARCHIVE_UNSAFE"
    INTERNAL_ERROR = "INTERNAL_ERROR"


# Canonical MIME strings
MIME_PDF = "application/pdf"
MIME_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MIME_DOC = "application/msword"
MIME_PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
MIME_PPT = "application/vnd.ms-powerpoint"
MIME_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MIME_XLS = "application/vnd.ms-excel"
MIME_CSV = "text/csv"
MIME_TXT = "text/plain"
MIME_RTF = "application/rtf"
MIME_HTML = "text/html"
MIME_JSON = "application/json"
MIME_ZIP = "application/zip"

MIME_JPEG = "image/jpeg"
MIME_PNG = "image/png"
MIME_WEBP = "image/webp"
MIME_HEIC = "image/heic"
MIME_HEIF = "image/heif"
MIME_GIF = "image/gif"
MIME_BMP = "image/bmp"
MIME_TIFF = "image/tiff"
MIME_SVG = "image/svg+xml"

MIME_MP3 = "audio/mpeg"
MIME_WAV = "audio/wav"
MIME_AAC = "audio/aac"
MIME_MP4 = "video/mp4"
MIME_MOV = "video/quicktime"
MIME_MKV = "video/x-matroska"
MIME_WEBM = "video/webm"

SESSION_HEADER_NAME = "X-Session-Token"
REQUEST_ID_HEADER = "X-Request-ID"

SENSITIVE_PARAMETER_KEYS = frozenset({
    "password",
    "user_password",
    "owner_password",
})
