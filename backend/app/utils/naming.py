"""Safe filename sanitization, storage key generation, and HTTP download headers."""

from __future__ import annotations

import re
import uuid
from pathlib import PurePosixPath, PureWindowsPath
from urllib.parse import quote

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")
_ILLEGAL_WIN_CHARS_RE = re.compile(r'[<>:"/\\|?*]')
_SAFE_EXT_RE = re.compile(r"^[a-z0-9]{1,10}$")

_WINDOWS_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})


def extract_client_basename(raw_filename: str | None) -> str:
    """Extract only the final path component across POSIX and Windows path styles."""
    if not raw_filename:
        return ""
    # Replace backslashes first so POSIX PurePosixPath also splits Windows-style paths cleanly
    normalized = raw_filename.replace("\\", "/")
    name = PurePosixPath(normalized).name
    name = PureWindowsPath(name).name
    return name


def sanitize_display_filename(raw_filename: str | None, fallback: str = "uploaded_file") -> str:
    """Sanitize a user-supplied filename for display/download metadata while preserving safe Unicode."""
    base = extract_client_basename(raw_filename)
    base = _CONTROL_CHARS_RE.sub("", base)
    base = _ILLEGAL_WIN_CHARS_RE.sub("_", base)
    base = base.strip(" .")

    if not base or base in {".", ".."}:
        return fallback

    stem, dot, ext = base.rpartition(".")
    candidate_stem = stem if dot else base
    if candidate_stem.upper() in _WINDOWS_RESERVED_NAMES:
        candidate_stem = f"_{candidate_stem}"
        base = f"{candidate_stem}.{ext}" if dot else candidate_stem

    if len(base) > 180:
        if dot and len(ext) <= 12:
            max_stem = 180 - len(ext) - 1
            base = f"{candidate_stem[:max_stem]}.{ext}"
        else:
            base = base[:180]
    return base


def extract_safe_extension(filename: str | None) -> str:
    """Return normalized lowercase extension without leading dot, or empty string."""
    base = extract_client_basename(filename)
    if "." not in base:
        return ""
    ext = base.rsplit(".", 1)[-1].strip().lower()
    if _SAFE_EXT_RE.match(ext):
        return ext
    return ""


def generate_storage_key(folder: str, extension: str | None = None) -> str:
    """Generate an opaque UUID-based storage key independent of original filenames."""
    clean_folder = folder.strip("/").lower()
    token = uuid.uuid4().hex
    if extension:
        clean_ext = extension.lstrip(".").lower()
        if _SAFE_EXT_RE.match(clean_ext):
            return f"{clean_folder}/{token}.{clean_ext}"
    return f"{clean_folder}/{token}"


def build_output_filename(original_name: str, output_ext: str, suffix: str = "") -> str:
    """Build a safe, Unicode-preserving output filename from the original upload name."""
    sanitized = sanitize_display_filename(original_name, fallback="document")
    stem = sanitized.rsplit(".", 1)[0] if "." in sanitized else sanitized
    clean_ext = output_ext.lstrip(".").lower()
    clean_suffix = suffix.strip()
    candidate = f"{stem}{clean_suffix}.{clean_ext}" if clean_ext else f"{stem}{clean_suffix}"
    return sanitize_display_filename(candidate, fallback=f"output.{clean_ext or 'bin'}")


def build_content_disposition(filename: str) -> str:
    """Build RFC 6266 Content-Disposition header supporting Unicode & spaces safely."""
    safe_name = sanitize_display_filename(filename, fallback="download.bin")
    ascii_fallback = safe_name.encode("ascii", errors="ignore").decode("ascii").strip(" .")
    if not ascii_fallback or ascii_fallback.startswith("."):
        ext = extract_safe_extension(safe_name)
        ascii_fallback = f"download.{ext}" if ext else "download.bin"
    ascii_fallback = ascii_fallback.replace('"', "")
    encoded = quote(safe_name, safe="")
    return f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{encoded}'
