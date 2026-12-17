"""Input file security validation: size caps, extension matching, and MIME verification."""

from __future__ import annotations

from app.config import Settings
from app.core.constants import ErrorCode
from app.core.exceptions import FileRejectedError
from app.services.file_detection import DetectedFileInfo
from app.utils.mime import (
    COMPATIBLE_DECLARED_MIMES,
    EXTENSION_TO_FORMAT,
    GENERIC_BINARY_MIMES,
    normalize_declared_mime,
)

# Extensions allowed in the workspace (unknown/executable extensions are explicitly blocked)
KNOWN_SAFE_EXTENSIONS = frozenset(EXTENSION_TO_FORMAT.keys())


class FileValidationService:
    """Validates uploaded files against size limits and extension/MIME spoofing."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def validate_size(self, size_bytes: int) -> None:
        if size_bytes <= 0:
            raise FileRejectedError(ErrorCode.INVALID_FILE, "Uploaded file cannot be empty.")
        if size_bytes > self._settings.max_upload_size_bytes:
            raise FileRejectedError(
                ErrorCode.FILE_TOO_LARGE,
                (
                    f"File size ({size_bytes} bytes) exceeds maximum allowed limit "
                    f"of {self._settings.max_upload_size_bytes} bytes."
                ),
                details={"max_upload_size_bytes": self._settings.max_upload_size_bytes},
                status_code=413,
            )

    def validate_detected_file(
        self,
        *,
        detected: DetectedFileInfo,
        declared_mime: str | None,
    ) -> None:
        """Verify extension consistency and declared MIME consistency against real signature."""
        self.validate_size(detected.size_bytes)

        ext = detected.declared_extension
        if ext:
            if ext == "svg" or ext not in KNOWN_SAFE_EXTENSIONS:
                raise FileRejectedError(
                    ErrorCode.UNSUPPORTED_FORMAT,
                    f"File extension '.{ext}' is not supported.",
                    details={"declared_extension": ext, "detected_format": detected.detected_format},
                )

            expected_fmt = EXTENSION_TO_FORMAT.get(ext)
            if expected_fmt and expected_fmt != detected.detected_format:
                # Allow plain text files saved with .csv ONLY if detected as txt and vice-versa?
                # No: if someone uploads a binary or wrong-format file (e.g., PNG named .pdf, PDF named .docx), reject!
                # Note: _identify_text_format already keeps .csv -> csv and .txt -> txt when valid text.
                raise FileRejectedError(
                    ErrorCode.EXTENSION_MISMATCH,
                    (
                        f"File extension '.{ext}' does not match detected content format "
                        f"'{detected.detected_format.upper()}' ({detected.detected_mime})."
                    ),
                    details={
                        "declared_extension": ext,
                        "expected_format": expected_fmt,
                        "detected_format": detected.detected_format,
                        "detected_mime": detected.detected_mime,
                    },
                )

        normalized_declared = normalize_declared_mime(declared_mime)
        if normalized_declared and normalized_declared not in GENERIC_BINARY_MIMES:
            compatible = COMPATIBLE_DECLARED_MIMES.get(detected.detected_format, set())
            if normalized_declared not in compatible and normalized_declared != detected.detected_mime:
                raise FileRejectedError(
                    ErrorCode.MIME_MISMATCH,
                    (
                        f"Declared MIME type '{normalized_declared}' does not match detected "
                        f"type '{detected.detected_mime}'."
                    ),
                    details={
                        "declared_mime": normalized_declared,
                        "detected_mime": detected.detected_mime,
                        "detected_format": detected.detected_format,
                    },
                )
