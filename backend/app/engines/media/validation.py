"""Output artifact validation for FFmpeg media, thumbnails, and metadata reports."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.config import Settings
from app.core.exceptions import ProcessingError
from app.engines.documents.validation import validate_json_artifact, validate_zip_artifact
from app.engines.images.validation import validate_image_output
from app.engines.media.probe import probe_media_file

_EXPECTED_CONTAINER_TOKENS: dict[str, tuple[str, ...]] = {
    "mp4": ("mp4", "mov"),
    "mov": ("mov", "mp4"),
    "mkv": ("matroska",),
    "webm": ("webm",),
    "mp3": ("mp3",),
    "wav": ("wav",),
    "aac": ("m4a", "mp4", "aac", "mov"),
}


def validate_media_output(
    path: Path,
    output_format: str,
    settings: Settings,
    *,
    expect_video: bool = False,
    expect_audio: bool = False,
    filename: str | None = None,
) -> dict[str, Any]:
    """Validate FFmpeg-produced media, image thumbnail, ZIP archive, or JSON metadata output."""
    fmt = output_format.lower().lstrip(".")
    if fmt == "json":
        return validate_json_artifact(path)
    if fmt == "zip":
        return validate_zip_artifact(path)
    if fmt in {"jpg", "png", "gif"}:
        return validate_image_output(
            path,
            fmt,
            max_pixels=settings.max_image_pixels,
            max_dimension=settings.max_image_dimension,
        )

    if not path.is_file() or path.stat().st_size == 0:
        raise ProcessingError("Generated media output is missing or empty.")

    probe = probe_media_file(path, settings)
    if probe.duration_seconds is None or probe.duration_seconds <= 0:
        raise ProcessingError("Generated media output has zero or unreadable duration.")
    if probe.has_unknown_codec:
        raise ProcessingError("Generated media output contains an invalid or unrecognized codec.")

    expected_tokens = _EXPECTED_CONTAINER_TOKENS.get(fmt)
    if expected_tokens:
        container_lower = probe.container_format.lower()
        if not any(tok in container_lower for tok in expected_tokens):
            raise ProcessingError(
                f"Generated container '{probe.container_format}' does not match expected '{fmt.upper()}'."
            )

    if expect_video:
        if not probe.has_video:
            raise ProcessingError("Generated video output is missing a valid video stream.")
        pv = probe.primary_video or {}
        width = pv.get("width") or 0
        height = pv.get("height") or 0
        if width < 1 or height < 1:
            raise ProcessingError("Generated video output has invalid zero pixel dimensions.")
        if width > settings.max_media_dimension or height > settings.max_media_dimension:
            raise ProcessingError("Generated video output exceeds maximum configured dimensions.")
    elif probe.has_video:
        raise ProcessingError("Generated audio output unexpectedly contains a video stream.")

    if expect_audio and not probe.has_audio:
        raise ProcessingError("Generated media output is missing an expected audio stream.")

    subtype = "m4a" if (fmt == "aac" and ("m4a" in probe.container_format.lower() or path.suffix.lower() == ".m4a")) else None
    return probe.to_safe_metadata(filename=filename, media_subtype=subtype)
