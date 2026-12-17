"""Canonical MIME type, extension, and format mapping tables."""

from __future__ import annotations

from app.core.constants import (
    FileCategory,
    MIME_AAC,
    MIME_BMP,
    MIME_CSV,
    MIME_DOC,
    MIME_DOCX,
    MIME_GIF,
    MIME_HEIC,
    MIME_HEIF,
    MIME_HTML,
    MIME_JPEG,
    MIME_JSON,
    MIME_MKV,
    MIME_MOV,
    MIME_MP3,
    MIME_MP4,
    MIME_PDF,
    MIME_PNG,
    MIME_PPT,
    MIME_PPTX,
    MIME_RTF,
    MIME_SVG,
    MIME_TIFF,
    MIME_TXT,
    MIME_WAV,
    MIME_WEBM,
    MIME_WEBP,
    MIME_XLS,
    MIME_XLSX,
    MIME_ZIP,
)

# Canonical format_id -> (canonical_mime, category, extensions)
FORMAT_REGISTRY: dict[str, tuple[str, FileCategory, tuple[str, ...]]] = {
    "pdf": (MIME_PDF, FileCategory.DOCUMENT, ("pdf",)),
    "docx": (MIME_DOCX, FileCategory.DOCUMENT, ("docx",)),
    "doc": (MIME_DOC, FileCategory.DOCUMENT, ("doc",)),
    "pptx": (MIME_PPTX, FileCategory.DOCUMENT, ("pptx",)),
    "ppt": (MIME_PPT, FileCategory.DOCUMENT, ("ppt",)),
    "xlsx": (MIME_XLSX, FileCategory.DOCUMENT, ("xlsx",)),
    "xls": (MIME_XLS, FileCategory.DOCUMENT, ("xls",)),
    "csv": (MIME_CSV, FileCategory.DOCUMENT, ("csv",)),
    "txt": (MIME_TXT, FileCategory.DOCUMENT, ("txt",)),
    "rtf": (MIME_RTF, FileCategory.DOCUMENT, ("rtf",)),
    "html": (MIME_HTML, FileCategory.DOCUMENT, ("html", "htm")),
    "json": (MIME_JSON, FileCategory.DOCUMENT, ("json",)),
    "zip": (MIME_ZIP, FileCategory.ARCHIVE, ("zip",)),
    "jpg": (MIME_JPEG, FileCategory.IMAGE, ("jpg", "jpeg")),
    "png": (MIME_PNG, FileCategory.IMAGE, ("png",)),
    "webp": (MIME_WEBP, FileCategory.IMAGE, ("webp",)),
    "heic": (MIME_HEIC, FileCategory.IMAGE, ("heic", "heif")),
    "gif": (MIME_GIF, FileCategory.IMAGE, ("gif",)),
    "bmp": (MIME_BMP, FileCategory.IMAGE, ("bmp",)),
    "tiff": (MIME_TIFF, FileCategory.IMAGE, ("tif", "tiff")),
    "svg": (MIME_SVG, FileCategory.IMAGE, ("svg",)),
    "mp3": (MIME_MP3, FileCategory.AUDIO, ("mp3",)),
    "wav": (MIME_WAV, FileCategory.AUDIO, ("wav",)),
    "aac": (MIME_AAC, FileCategory.AUDIO, ("aac", "m4a")),
    "mp4": (MIME_MP4, FileCategory.VIDEO, ("mp4",)),
    "mov": (MIME_MOV, FileCategory.VIDEO, ("mov",)),
    "mkv": (MIME_MKV, FileCategory.VIDEO, ("mkv",)),
    "webm": (MIME_WEBM, FileCategory.VIDEO, ("webm",)),
}

EXTENSION_TO_FORMAT: dict[str, str] = {
    ext: fmt
    for fmt, (_, _, exts) in FORMAT_REGISTRY.items()
    for ext in exts
}

MIME_ALIASES: dict[str, str] = {
    "application/x-pdf": MIME_PDF,
    "image/jpg": MIME_JPEG,
    "image/pjpeg": MIME_JPEG,
    "image/x-png": MIME_PNG,
    "image/heif": MIME_HEIC,
    "image/x-heic": MIME_HEIC,
    "image/x-heif": MIME_HEIC,
    "text/comma-separated-values": MIME_CSV,
    "application/csv": MIME_CSV,
    "application/vnd.ms-excel": MIME_XLS,  # Windows browsers sometimes declare CSV as vnd.ms-excel
    "text/rtf": MIME_RTF,
    "text/json": MIME_JSON,
    "application/xhtml+xml": MIME_HTML,
    "audio/x-wav": MIME_WAV,
    "audio/wave": MIME_WAV,
    "audio/mp3": MIME_MP3,
    "audio/x-mpeg": MIME_MP3,
    "audio/x-m4a": MIME_AAC,
    "audio/m4a": MIME_AAC,
    "video/x-m4v": MIME_MP4,
    "application/x-zip-compressed": MIME_ZIP,
}

# Set of MIME types considered compatible when browsers report generic or legacy aliases for an inspected format
COMPATIBLE_DECLARED_MIMES: dict[str, set[str]] = {
    "pdf": {MIME_PDF, "application/x-pdf"},
    "docx": {MIME_DOCX, MIME_ZIP},
    "doc": {MIME_DOC, "application/x-ole-storage"},
    "pptx": {MIME_PPTX, MIME_ZIP},
    "ppt": {MIME_PPT, "application/x-ole-storage"},
    "xlsx": {MIME_XLSX, MIME_ZIP},
    "xls": {MIME_XLS, "application/x-ole-storage"},
    "csv": {MIME_CSV, MIME_TXT, "application/csv", "text/comma-separated-values", MIME_XLS},
    "txt": {MIME_TXT, "text/markdown", "application/csv", MIME_CSV},
    "rtf": {MIME_RTF, "text/rtf", MIME_TXT},
    "html": {MIME_HTML, "application/xhtml+xml", MIME_TXT},
    "json": {MIME_JSON, "text/json", MIME_TXT},
    "zip": {MIME_ZIP, "application/x-zip-compressed"},
    "jpg": {MIME_JPEG, "image/jpg", "image/pjpeg"},
    "png": {MIME_PNG, "image/x-png"},
    "webp": {MIME_WEBP},
    "heic": {MIME_HEIC, MIME_HEIF, "image/heic-sequence", "image/heif-sequence"},
    "gif": {MIME_GIF},
    "bmp": {MIME_BMP, "image/x-ms-bmp"},
    "tiff": {MIME_TIFF},
    "mp3": {MIME_MP3, "audio/mp3", "audio/x-mpeg"},
    "wav": {MIME_WAV, "audio/x-wav", "audio/wave"},
    "aac": {MIME_AAC, "audio/mp4", "audio/x-aac", "audio/x-m4a", "audio/m4a"},
    "mp4": {MIME_MP4, "video/x-m4v", "application/mp4"},
    "mov": {MIME_MOV},
    "mkv": {MIME_MKV},
    "webm": {MIME_WEBM, "audio/webm"},
}

GENERIC_BINARY_MIMES = frozenset({
    "",
    "application/octet-stream",
    "binary/octet-stream",
    "application/x-unknown",
})


def get_format_info(format_id: str) -> tuple[str, FileCategory, tuple[str, ...]] | None:
    """Return canonical (mime, category, extensions) for a format identifier."""
    return FORMAT_REGISTRY.get(format_id.lower())


def normalize_declared_mime(mime: str | None) -> str:
    """Normalize client-supplied Content-Type string without parameters."""
    if not mime:
        return ""
    base = mime.split(";", 1)[0].strip().lower()
    return MIME_ALIASES.get(base, base)
