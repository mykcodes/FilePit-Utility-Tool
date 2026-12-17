"""Output validation for processed image artifacts, PDFs, and JSON metadata."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image, UnidentifiedImageError

from app.core.exceptions import ProcessingError
from app.engines.documents.validation import validate_json_artifact, validate_pdf_artifact

try:
    import pillow_heif

    pillow_heif.register_heif_opener()
    HEIF_AVAILABLE = True
except Exception:
    HEIF_AVAILABLE = False

_EXPECTED_PILLOW_FORMATS: dict[str, set[str]] = {
    "jpg": {"JPEG"},
    "png": {"PNG"},
    "webp": {"WEBP"},
    "heic": {"HEIF", "HEIC"},
    "tiff": {"TIFF"},
    "gif": {"GIF"},
}


def validate_image_output(
    path: Path,
    output_format: str,
    *,
    max_pixels: int,
    max_dimension: int,
) -> dict[str, Any]:
    """Validate image, PDF, or JSON output artifact produced by ImageProcessingEngine."""
    fmt = output_format.lower()
    if fmt == "pdf":
        return validate_pdf_artifact(path)
    if fmt == "json":
        return validate_json_artifact(path)

    if not path.is_file() or path.stat().st_size == 0:
        raise ProcessingError("Generated image output is missing or empty.")

    Image.MAX_IMAGE_PIXELS = max_pixels
    expected_pil_formats = _EXPECTED_PILLOW_FORMATS.get(fmt)
    if expected_pil_formats is None:
        raise ProcessingError(f"Unsupported image validation target format '{fmt}'.")

    try:
        with path.open("rb") as handle:
            with Image.open(handle) as img:
                img.verify()
        with path.open("rb") as handle:
            with Image.open(handle) as img:
                img.load()
                width, height = img.size
                detected_pil_fmt = (img.format or "").upper()
                mode = img.mode
                n_frames = int(getattr(img, "n_frames", 1))
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError, SyntaxError, EOFError) as exc:
        raise ProcessingError("Generated image output failed structural integrity verification.") from exc

    if width < 1 or height < 1:
        raise ProcessingError("Generated image has invalid zero dimensions.")
    if width > max_dimension or height > max_dimension or (width * height) > max_pixels:
        raise ProcessingError("Generated image exceeds maximum configured pixel/dimension limits.")
    if detected_pil_fmt not in expected_pil_formats:
        raise ProcessingError(
            f"Generated image format '{detected_pil_fmt}' does not match expected '{fmt.upper()}'."
        )

    return {
        "width": width,
        "height": height,
        "mode": mode,
        "image_format": detected_pil_fmt,
        "frame_count": n_frames,
        "output_size_bytes": path.stat().st_size,
    }
