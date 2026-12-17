"""Independent file signature, format, MIME, and metadata detection engine."""

from __future__ import annotations

import codecs
import csv
import io
import json
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import openpyxl
import pymupdf
from docx import Document as DocxDocument
from PIL import ExifTags, Image, UnidentifiedImageError
from pptx import Presentation

try:
    import pillow_heif

    pillow_heif.register_heif_opener()
    HEIF_SUPPORT_AVAILABLE = True
except Exception:
    HEIF_SUPPORT_AVAILABLE = False

from app.config import Settings
from app.core.constants import ErrorCode, FileCategory
from app.core.exceptions import AppError, FileRejectedError
from app.core.security import validate_zip_archive_safety
from app.engines.media.discovery import discover_ffmpeg, discover_ffprobe
from app.engines.media.probe import probe_media_file
from app.utils.file_hash import compute_sha256_file
from app.utils.mime import FORMAT_REGISTRY, get_format_info
from app.utils.naming import extract_safe_extension, sanitize_display_filename

# Set conservative decompression-bomb ceiling for Pillow metadata inspection (50 MP)
Image.MAX_IMAGE_PIXELS = 50_000_000

EXECUTABLE_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"MZ", "Windows PE/MZ executable"),
    (b"\x7fELF", "ELF executable"),
    (b"\xfe\xed\xfa\xce", "Mach-O executable"),
    (b"\xfe\xed\xfa\xcf", "Mach-O 64-bit executable"),
    (b"\xca\xfe\xba\xbe", "Universal binary / Java class"),
)


@dataclass(slots=True)
class DetectedFileInfo:
    """Comprehensive inspection output for an uploaded file."""

    original_filename: str
    declared_extension: str
    detected_format: str
    detected_extension: str
    detected_mime: str
    category: FileCategory
    file_signature: str
    size_bytes: int
    sha256_hash: str
    metadata: dict[str, Any] = field(default_factory=dict)
    is_supported: bool = True
    support_note: str | None = None


class FileDetectionService:
    """Inspects file bytes, container internals, and format metadata without trusting client claims."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def detect(self, file_path: Path, raw_filename: str | None) -> DetectedFileInfo:
        """Inspect file at file_path and return authoritative format, MIME, hash, and metadata."""
        if not file_path.is_file():
            raise FileRejectedError(ErrorCode.INVALID_FILE, "Uploaded file could not be read.")

        size_bytes = file_path.stat().st_size
        if size_bytes == 0:
            raise FileRejectedError(ErrorCode.INVALID_FILE, "Uploaded file is empty (0 bytes).")

        safe_name = sanitize_display_filename(raw_filename)
        declared_ext = extract_safe_extension(safe_name)
        sha256_hash = compute_sha256_file(file_path)

        with file_path.open("rb") as handle:
            header = handle.read(4096)

        self._reject_executable_signatures(header)

        fmt, signature_desc = self._identify_format(file_path, header, declared_ext)
        info = get_format_info(fmt)
        if info is None:
            raise FileRejectedError(
                ErrorCode.UNSUPPORTED_FORMAT,
                "The uploaded file format is unrecognized or unsupported.",
            )
        detected_mime, category, canonical_exts = info
        detected_ext = declared_ext if declared_ext in canonical_exts else canonical_exts[0]

        metadata, is_supported, support_note = self._inspect_metadata_and_integrity(
            file_path=file_path,
            fmt=fmt,
            category=category,
        )

        return DetectedFileInfo(
            original_filename=safe_name,
            declared_extension=declared_ext,
            detected_format=fmt,
            detected_extension=detected_ext,
            detected_mime=detected_mime,
            category=category,
            file_signature=signature_desc,
            size_bytes=size_bytes,
            sha256_hash=sha256_hash,
            metadata=metadata,
            is_supported=is_supported,
            support_note=support_note,
        )

    def _reject_executable_signatures(self, header: bytes) -> None:
        for magic, label in EXECUTABLE_SIGNATURES:
            if header.startswith(magic):
                raise FileRejectedError(
                    ErrorCode.INVALID_FILE,
                    f"Executable or binary program files ({label}) are not permitted.",
                )

    def _identify_format(self, file_path: Path, header: bytes, declared_ext: str) -> tuple[str, str]:
        # 1. PDF (%PDF- within first 1024 bytes)
        if b"%PDF-" in header[:1024]:
            return "pdf", "PDF (%PDF-)"

        # 2. ZIP / OOXML containers (PK\x03\x04)
        if header.startswith(b"PK\x03\x04") or header.startswith(b"PK\x05\x06"):
            return self._identify_zip_container(file_path)

        # 3. Legacy OLE2 Compound Document (\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1)
        if header.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
            return self._identify_ole_document(file_path, declared_ext)

        # 4. RTF
        if header.lstrip().startswith(b"{\\rtf"):
            return "rtf", "RTF ({\\rtf)"

        # 5. Images
        if header.startswith(b"\xff\xd8\xff"):
            return "jpg", "JPEG (FF D8 FF)"
        if header.startswith(b"\x89PNG\r\n\x1a\n"):
            return "png", "PNG (89 50 4E 47)"
        if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
            return "webp", "WebP (RIFF/WEBP)"
        if header.startswith((b"GIF87a", b"GIF89a")):
            return "gif", "GIF (GIF87a/89a)"
        if header.startswith(b"BM"):
            return "bmp", "BMP (42 4D)"
        if header.startswith((b"II*\x00", b"MM\x00*")):
            return "tiff", "TIFF (II*/MM*)"

        # 6. Media containers & audio streams
        if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WAVE":
            return "wav", "WAV (RIFF/WAVE)"
        if header.startswith(b"\x1a\x45\xdf\xa3"):
            lower_head = header[:512].lower()
            if b"webm" in lower_head:
                return "webm", "WebM (EBML/webm)"
            if b"matroska" in lower_head:
                return "mkv", "Matroska (EBML/matroska)"
        if len(header) >= 12 and header[4:8] == b"ftyp":
            brand = header[8:12]
            if brand == b"qt  ":
                return "mov", "QuickTime MOV (ftyp qt)"
            if brand in (b"M4A ", b"M4B "):
                return "aac", "M4A/AAC (ftyp M4A)"
            if brand in (b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"msf1"):
                return "heic", f"HEIC/HEIF (ftyp {brand.decode('ascii', errors='ignore').strip()})"
            if brand == b"mif1":
                # mif1 can wrap HEIC/HEIF or AVIF; distinguish compatible brands in header
                brands_region = header[12:64]
                if b"avif" in brands_region and b"heic" not in brands_region and b"heix" not in brands_region:
                    raise FileRejectedError(
                        ErrorCode.UNSUPPORTED_FORMAT,
                        "AVIF image format is currently outside supported image operations.",
                    )
                return "heic", "HEIC/HEIF (ftyp mif1)"
            if brand in (b"mp41", b"mp42", b"isom", b"iso2", b"iso5", b"iso6", b"avc1", b"M4V "):
                if declared_ext == "m4a" and discover_ffprobe(self._settings) is not None:
                    try:
                        probe = probe_media_file(file_path, self._settings)
                        if not probe.has_video and probe.has_audio:
                            return "aac", "M4A Audio (ISO BMFF)"
                    except AppError:
                        pass
                return "mp4", f"MP4 (ftyp {brand.decode('ascii', errors='ignore').strip()})"
        if header.startswith(b"ID3") or (
            len(header) >= 2 and header[0] == 0xFF and (header[1] & 0xE0) == 0xE0
        ):
            # Distinguish ADTS AAC vs MPEG audio frame headers
            if not header.startswith(b"ID3") and len(header) >= 2 and (header[1] & 0xF6) == 0xF0:
                return "aac", "AAC ADTS stream"
            return "mp3", "MP3 audio"

        # 7. Plain-text & CSV inspection (only when content decodes cleanly as text)
        text_fmt, text_sig = self._identify_text_format(file_path, declared_ext)
        if text_fmt is not None:
            return text_fmt, text_sig

        raise FileRejectedError(
            ErrorCode.UNSUPPORTED_FORMAT,
            "Unable to recognize a supported file signature.",
        )

    def _identify_zip_container(self, file_path: Path) -> tuple[str, str]:
        infos = validate_zip_archive_safety(
            file_path,
            max_entries=self._settings.max_archive_entries,
            max_uncompressed_bytes=self._settings.max_archive_uncompressed_bytes,
            max_compression_ratio=self._settings.max_compression_ratio,
            allow_encrypted=True,
        )
        names = {info.filename for info in infos}
        is_encrypted = any(bool(info.flag_bits & 0x1) for info in infos)
        if "[Content_Types].xml" in names:
            if any(name.startswith("word/") and name.endswith("document.xml") for name in names):
                if is_encrypted:
                    raise FileRejectedError(
                        code=ErrorCode.INVALID_FILE,
                        message="Encrypted or password-protected Office OOXML documents are not supported.",
                    )
                return "docx", "OOXML DOCX (PKZIP + word/document.xml)"
            if any(name.startswith("ppt/") and name.endswith("presentation.xml") for name in names):
                if is_encrypted:
                    raise FileRejectedError(
                        code=ErrorCode.INVALID_FILE,
                        message="Encrypted or password-protected Office OOXML documents are not supported.",
                    )
                return "pptx", "OOXML PPTX (PKZIP + ppt/presentation.xml)"
            if any(name.startswith("xl/") and name.endswith("workbook.xml") for name in names):
                if is_encrypted:
                    raise FileRejectedError(
                        code=ErrorCode.INVALID_FILE,
                        message="Encrypted or password-protected Office OOXML documents are not supported.",
                    )
                return "xlsx", "OOXML XLSX (PKZIP + xl/workbook.xml)"
        return "zip", "ZIP Archive (PK 03 04)"

    def _identify_ole_document(self, file_path: Path, declared_ext: str) -> tuple[str, str]:
        with file_path.open("rb") as handle:
            sample = handle.read(262_144)
        # OLE2 directory entries encode stream names in UTF-16LE
        if "WordDocument".encode("utf-16le") in sample:
            return "doc", "OLE2 Compound Document (WordDocument)"
        if "PowerPoint Document".encode("utf-16le") in sample:
            return "ppt", "OLE2 Compound Document (PowerPoint Document)"
        if "Workbook".encode("utf-16le") in sample or "Book".encode("utf-16le") in sample:
            return "xls", "OLE2 Compound Document (Workbook)"
        if declared_ext in {"doc", "ppt", "xls"}:
            return declared_ext, "OLE2 Compound Document (D0 CF 11 E0)"
        return "doc", "OLE2 Compound Document (D0 CF 11 E0)"

    def _identify_text_format(self, file_path: Path, declared_ext: str) -> tuple[str | None, str]:
        if declared_ext == "svg":
            raise FileRejectedError(
                ErrorCode.UNSUPPORTED_FORMAT,
                "Direct SVG uploads are not supported.",
            )

        with file_path.open("rb") as handle:
            sample = handle.read(65536)

        encoding: str | None = None
        is_small = len(sample) < 65536
        if sample.startswith(b"\xef\xbb\xbf"):
            encoding = "utf-8-sig"
        elif sample.startswith((b"\xff\xfe", b"\xfe\xff")):
            encoding = "utf-16"
        else:
            if b"\x00" in sample:
                return None, ""
            for candidate in ("utf-8", "cp1252"):
                try:
                    codecs.getincrementaldecoder(candidate)("strict").decode(sample, final=is_small)
                    encoding = candidate
                    break
                except UnicodeDecodeError:
                    continue

        if encoding is None:
            return None, ""

        text_sample = codecs.getincrementaldecoder(encoding)("strict").decode(sample, final=is_small)
        if not text_sample:
            return None, ""

        # Reject binary blobs that accidentally decode under single-byte cp1252
        disallowed_ctrl = sum(
            1 for ch in text_sample if ord(ch) < 32 and ch not in ("\r", "\n", "\t")
        )
        if disallowed_ctrl / max(len(text_sample), 1) > 0.02:
            return None, ""

        if declared_ext == "csv":
            return "csv", f"CSV text ({encoding})"
        if declared_ext == "json":
            return "json", f"JSON text ({encoding})"
        if declared_ext in {"html", "htm"}:
            return "html", f"HTML document ({encoding})"
        if declared_ext == "txt":
            return "txt", f"Plain text ({encoding})"

        # Heuristic for extensionless text files
        lines = [line for line in text_sample.splitlines() if line.strip()]
        if len(lines) >= 2:
            first_commas = lines[0].count(",")
            if first_commas >= 1 and all(line.count(",") == first_commas for line in lines[:5]):
                return "csv", f"CSV text ({encoding})"
        return "txt", f"Plain text ({encoding})"

    def _inspect_metadata_and_integrity(
        self,
        *,
        file_path: Path,
        fmt: str,
        category: FileCategory,
    ) -> tuple[dict[str, Any], bool, str | None]:
        """Validate structural integrity and extract safe metadata (never document body content)."""
        if fmt == "pdf":
            return self._inspect_pdf(file_path)
        if fmt == "docx":
            return self._inspect_docx(file_path)
        if fmt == "pptx":
            return self._inspect_pptx(file_path)
        if fmt == "xlsx":
            return self._inspect_xlsx(file_path)
        if fmt == "csv":
            return self._inspect_csv(file_path)
        if fmt == "txt":
            return self._inspect_txt(file_path)
        if fmt == "json":
            return self._inspect_json(file_path)
        if fmt == "html":
            return self._inspect_html(file_path)

        if category == FileCategory.IMAGE:
            meta = self._inspect_image(file_path, fmt)
            if fmt in {"jpg", "png", "webp", "tiff"}:
                return meta, True, None
            if fmt == "heic":
                if HEIF_SUPPORT_AVAILABLE:
                    return meta, True, None
                return (
                    meta,
                    False,
                    "HEIC/HEIF image detected, but 'pillow-heif' is unavailable on this server.",
                )
            return (
                meta,
                False,
                f"Detected {fmt.upper()} image format, which is currently outside supported image operations (JPG, PNG, WebP, HEIC, TIFF).",
            )

        if category in {FileCategory.AUDIO, FileCategory.VIDEO}:
            return self._inspect_media(file_path=file_path, fmt=fmt, category=category)

        if fmt in {"doc", "ppt", "xls", "rtf"}:
            return (
                {"legacy_format": fmt},
                False,
                f"Detected {fmt.upper()} format, which is currently outside supported document conversions.",
            )

        if fmt == "zip":
            return self._inspect_zip(file_path)

        return {}, False, "Format detected but processing is not currently supported."

    def _inspect_pdf(self, file_path: Path) -> tuple[dict[str, Any], bool, str | None]:
        try:
            with pymupdf.open(str(file_path)) as doc:
                is_encrypted = bool(doc.is_encrypted or doc.needs_pass)
                page_count = len(doc) if not doc.needs_pass else 0
                raw_meta = doc.metadata or {}
                meta: dict[str, Any] = {
                    "page_count": page_count,
                    "encrypted": is_encrypted,
                    "title": (raw_meta.get("title") or "").strip() or None,
                    "author": (raw_meta.get("author") or "").strip() or None,
                    "creator": (raw_meta.get("creator") or "").strip() or None,
                    "producer": (raw_meta.get("producer") or "").strip() or None,
                }
        except Exception as exc:
            raise FileRejectedError(
                ErrorCode.CORRUPTED_FILE,
                "The uploaded PDF file appears to be corrupted or unreadable.",
            ) from exc

        if meta["encrypted"]:
            return (
                meta,
                True,
                "Password-protected PDF detected. Decrypt with 'pdf_decrypt' before running other PDF operations.",
            )
        if meta["page_count"] < 1:
            raise FileRejectedError(
                ErrorCode.CORRUPTED_FILE,
                "The uploaded PDF contains zero readable pages.",
            )
        return meta, True, None

    def _inspect_docx(self, file_path: Path) -> tuple[dict[str, Any], bool, str | None]:
        try:
            with file_path.open("rb") as handle:
                doc = DocxDocument(handle)
                props = doc.core_properties
                meta: dict[str, Any] = {
                    "paragraph_count": len(doc.paragraphs),
                    "table_count": len(doc.tables),
                    "section_count": len(doc.sections),
                    "title": (props.title or "").strip() or None,
                    "author": (props.author or "").strip() or None,
                }
            return meta, True, None
        except Exception as exc:
            raise FileRejectedError(
                ErrorCode.CORRUPTED_FILE,
                "The uploaded DOCX file is corrupted or not a valid Word OpenXML document.",
            ) from exc

    def _inspect_pptx(self, file_path: Path) -> tuple[dict[str, Any], bool, str | None]:
        try:
            with file_path.open("rb") as handle:
                prs = Presentation(handle)
                props = prs.core_properties
                meta: dict[str, Any] = {
                    "slide_count": len(prs.slides),
                    "title": (props.title or "").strip() or None,
                    "author": (props.author or "").strip() or None,
                }
            return meta, True, None
        except Exception as exc:
            raise FileRejectedError(
                ErrorCode.CORRUPTED_FILE,
                "The uploaded PPTX file is corrupted or not a valid PowerPoint OpenXML presentation.",
            ) from exc

    def _inspect_xlsx(self, file_path: Path) -> tuple[dict[str, Any], bool, str | None]:
        wb = None
        try:
            with file_path.open("rb") as handle:
                wb = openpyxl.load_workbook(handle, read_only=True, data_only=True)
                sheet_names = list(wb.sheetnames)
            meta: dict[str, Any] = {
                "sheet_count": len(sheet_names),
                "sheet_names": sheet_names,
            }
            return meta, True, None
        except Exception as exc:
            raise FileRejectedError(
                ErrorCode.CORRUPTED_FILE,
                "The uploaded XLSX file is corrupted or not a valid Excel OpenXML workbook.",
            ) from exc
        finally:
            if wb is not None:
                wb.close()

    def _inspect_csv(self, file_path: Path) -> tuple[dict[str, Any], bool, str | None]:
        encoding, sample = self._detect_text_encoding(file_path)
        try:
            try:
                dialect = csv.Sniffer().sniff(sample[:8192], delimiters=",;\t|")
                delimiter = dialect.delimiter
            except csv.Error:
                delimiter = ","
            row_count = 0
            max_cols = 0
            with file_path.open("r", encoding=encoding, errors="strict", newline="") as handle:
                reader = csv.reader(handle, delimiter=delimiter)
                for row in reader:
                    row_count += 1
                    if len(row) > max_cols:
                        max_cols = len(row)
        except (csv.Error, UnicodeDecodeError) as exc:
            raise FileRejectedError(
                ErrorCode.CORRUPTED_FILE,
                "The uploaded CSV file could not be parsed cleanly.",
            ) from exc

        return (
            {
                "encoding": encoding,
                "delimiter": delimiter,
                "row_count": row_count,
                "column_count": max_cols,
            },
            True,
            None,
        )

    def _inspect_txt(self, file_path: Path) -> tuple[dict[str, Any], bool, str | None]:
        encoding, _ = self._detect_text_encoding(file_path)
        line_count = 0
        char_count = 0
        try:
            with file_path.open("r", encoding=encoding, errors="strict") as handle:
                for line in handle:
                    line_count += 1
                    char_count += len(line)
        except UnicodeDecodeError as exc:
            raise FileRejectedError(
                ErrorCode.CORRUPTED_FILE,
                "Text file encoding could not be safely decoded.",
            ) from exc

        return (
            {
                "encoding": encoding,
                "line_count": line_count,
                "character_count": char_count,
            },
            True,
            None,
        )

    def _inspect_json(self, file_path: Path) -> tuple[dict[str, Any], bool, str | None]:
        encoding, _ = self._detect_text_encoding(file_path)
        try:
            with file_path.open("r", encoding=encoding, errors="strict") as handle:
                parsed = json.load(handle)
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError) as exc:
            raise FileRejectedError(
                ErrorCode.CORRUPTED_FILE,
                "The uploaded JSON file contains invalid JSON syntax.",
            ) from exc

        meta: dict[str, Any] = {
            "encoding": encoding,
            "valid_json": True,
            "top_level_type": type(parsed).__name__,
        }
        if isinstance(parsed, dict):
            meta["key_count"] = len(parsed)
        elif isinstance(parsed, list):
            meta["item_count"] = len(parsed)
        return meta, True, None

    def _inspect_html(self, file_path: Path) -> tuple[dict[str, Any], bool, str | None]:
        encoding, _ = self._detect_text_encoding(file_path)
        line_count = 0
        char_count = 0
        try:
            with file_path.open("r", encoding=encoding, errors="strict") as handle:
                for line in handle:
                    line_count += 1
                    char_count += len(line)
        except UnicodeDecodeError as exc:
            raise FileRejectedError(
                ErrorCode.CORRUPTED_FILE,
                "HTML file encoding could not be safely decoded.",
            ) from exc

        return (
            {
                "encoding": encoding,
                "line_count": line_count,
                "character_count": char_count,
            },
            True,
            None,
        )

    def _inspect_zip(self, file_path: Path) -> tuple[dict[str, Any], bool, str | None]:
        infos = validate_zip_archive_safety(
            file_path,
            max_entries=self._settings.max_archive_entries,
            max_uncompressed_bytes=self._settings.max_archive_uncompressed_bytes,
            max_compression_ratio=self._settings.max_compression_ratio,
            allow_encrypted=True,
        )
        total_uncompressed = sum(info.file_size for info in infos)
        total_compressed = sum(info.compress_size for info in infos)
        encrypted_count = sum(1 for info in infos if (info.flag_bits & 0x1))
        return (
            {
                "archive_detected": True,
                "entry_count": len(infos),
                "has_encrypted_entries": encrypted_count > 0,
                "encrypted_entry_count": encrypted_count,
                "total_uncompressed_bytes": total_uncompressed,
                "total_compressed_bytes": total_compressed,
                "entries_preview": [info.filename for info in infos[:25]],
            },
            True,
            None,
        )

    def _inspect_image(self, file_path: Path, fmt: str) -> dict[str, Any]:
        Image.MAX_IMAGE_PIXELS = self._settings.max_image_pixels
        if fmt == "heic" and not HEIF_SUPPORT_AVAILABLE:
            return {"image_format": "HEIF", "heif_decoder_available": False}
        try:
            with file_path.open("rb") as handle:
                with Image.open(handle) as img:
                    img.verify()
            with file_path.open("rb") as handle:
                with Image.open(handle) as img:
                    width, height = img.size
                    if (
                        width < 1
                        or height < 1
                        or width > self._settings.max_image_dimension
                        or height > self._settings.max_image_dimension
                        or (width * height) > self._settings.max_image_pixels
                    ):
                        raise FileRejectedError(
                            ErrorCode.FILE_TOO_LARGE,
                            (
                                f"Image dimensions ({width}x{height}) exceed configured safety limits "
                                f"(max {self._settings.max_image_dimension}px per side / "
                                f"{self._settings.max_image_pixels} total pixels)."
                            ),
                            status_code=413,
                        )
                    exif = img.getexif()
                    orientation = exif.get(ExifTags.Base.Orientation) if exif else None
                    disp_w, disp_h = (height, width) if orientation in {5, 6, 7, 8} else (width, height)
                    has_alpha = img.mode in {"RGBA", "LA", "PA"} or ("transparency" in img.info)
                    return {
                        "width": width,
                        "height": height,
                        "display_width": disp_w,
                        "display_height": disp_h,
                        "mode": img.mode,
                        "image_format": img.format,
                        "has_alpha": bool(has_alpha),
                        "has_exif": bool(exif and len(exif) > 0),
                        "exif_orientation": int(orientation) if orientation is not None else None,
                        "frame_count": int(getattr(img, "n_frames", 1)),
                    }
        except FileRejectedError:
            raise
        except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError, SyntaxError, EOFError) as exc:
            raise FileRejectedError(
                ErrorCode.CORRUPTED_FILE,
                "The uploaded image file is corrupted or exceeds safe image dimensions.",
            ) from exc

    def _inspect_media(
        self,
        *,
        file_path: Path,
        fmt: str,
        category: FileCategory,
    ) -> tuple[dict[str, Any], bool, str | None]:
        ff_exe = discover_ffmpeg(self._settings)
        fp_exe = discover_ffprobe(self._settings)
        if ff_exe is None or fp_exe is None:
            return (
                {"media_detected": True, "ffmpeg_available": False},
                False,
                "Media format detected accurately, but FFmpeg/FFprobe is unavailable on this server.",
            )

        try:
            probe = probe_media_file(file_path, self._settings, ffprobe_exe=fp_exe)
        except AppError as exc:
            raise FileRejectedError(
                ErrorCode.CORRUPTED_FILE,
                "The uploaded media file is corrupted, truncated, or unreadable.",
            ) from exc

        if probe.stream_count < 1:
            raise FileRejectedError(
                ErrorCode.CORRUPTED_FILE,
                "The uploaded media file contains zero readable streams.",
            )
        if probe.duration_seconds is None or probe.duration_seconds <= 0:
            raise FileRejectedError(
                ErrorCode.CORRUPTED_FILE,
                "The uploaded media file has zero duration or unreadable timing metadata.",
            )
        if probe.duration_seconds > self._settings.max_media_duration_seconds:
            raise FileRejectedError(
                ErrorCode.FILE_TOO_LARGE,
                (
                    f"Media duration ({probe.duration_seconds:.1f}s) exceeds maximum allowed limit "
                    f"of {self._settings.max_media_duration_seconds}s."
                ),
                details={"max_media_duration_seconds": self._settings.max_media_duration_seconds},
                status_code=413,
            )
        if probe.has_unknown_codec:
            raise FileRejectedError(
                ErrorCode.UNSUPPORTED_FORMAT,
                "The uploaded media file uses an unrecognized or unsupported codec.",
            )

        if category == FileCategory.VIDEO:
            if not probe.has_video:
                raise FileRejectedError(
                    ErrorCode.CORRUPTED_FILE,
                    "The uploaded video file contains no valid video stream.",
                )
            pv = probe.primary_video or {}
            width = pv.get("width") or 0
            height = pv.get("height") or 0
            if width < 1 or height < 1:
                raise FileRejectedError(
                    ErrorCode.CORRUPTED_FILE,
                    "The uploaded video stream declares invalid zero dimensions.",
                )
            if width > self._settings.max_media_dimension or height > self._settings.max_media_dimension:
                raise FileRejectedError(
                    ErrorCode.FILE_TOO_LARGE,
                    (
                        f"Video dimensions ({width}x{height}) exceed maximum allowed limit "
                        f"of {self._settings.max_media_dimension}px per side."
                    ),
                    details={"max_media_dimension": self._settings.max_media_dimension},
                    status_code=413,
                )
        elif category == FileCategory.AUDIO:
            if probe.has_video:
                raise FileRejectedError(
                    ErrorCode.EXTENSION_MISMATCH,
                    "Uploaded audio file unexpectedly contains a video stream.",
                )
            if not probe.has_audio:
                raise FileRejectedError(
                    ErrorCode.CORRUPTED_FILE,
                    "The uploaded audio file contains no valid audio stream.",
                )

        media_subtype: str | None = None
        if fmt == "aac":
            container = probe.container_format.lower()
            media_subtype = "m4a" if any(tok in container for tok in ("m4a", "mp4", "mov")) else "aac"

        return probe.to_safe_metadata(media_subtype=media_subtype), True, None

    @staticmethod
    def _detect_text_encoding(file_path: Path) -> tuple[str, str]:
        with file_path.open("rb") as handle:
            sample = handle.read(65536)

        is_small = len(sample) < 65536
        if sample.startswith(b"\xef\xbb\xbf"):
            enc = "utf-8-sig"
            return enc, codecs.getincrementaldecoder(enc)("strict").decode(sample, final=is_small)
        if sample.startswith((b"\xff\xfe", b"\xfe\xff")):
            enc = "utf-16"
            return enc, codecs.getincrementaldecoder(enc)("strict").decode(sample, final=is_small)

        for enc in ("utf-8", "cp1252"):
            try:
                text = codecs.getincrementaldecoder(enc)("strict").decode(sample, final=is_small)
                return enc, text
            except UnicodeDecodeError:
                continue
        raise FileRejectedError(
            ErrorCode.CORRUPTED_FILE,
            "Text file encoding could not be safely decoded.",
        )

    @staticmethod
    def _decode_text_bytes(raw: bytes) -> tuple[str, str]:
        for enc in ("utf-8-sig", "utf-8", "utf-16", "cp1252"):
            try:
                return raw.decode(enc), enc
            except UnicodeDecodeError:
                continue
        raise FileRejectedError(
            ErrorCode.CORRUPTED_FILE,
            "Text file encoding could not be safely decoded.",
        )
