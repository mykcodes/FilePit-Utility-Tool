"""Output artifact validation ensuring broken or empty outputs are never marked COMPLETED."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import openpyxl
import pymupdf
from docx import Document as DocxDocument
from PIL import Image

from app.core.exceptions import ProcessingError


def validate_pdf_artifact(
    path: Path,
    *,
    allow_encrypted: bool = False,
    password: str | None = None,
) -> dict[str, int]:
    """Verify generated PDF exists, starts with %PDF-, and opens cleanly with >=1 page."""
    if not path.is_file() or path.stat().st_size == 0:
        raise ProcessingError("Generated PDF output is missing or empty.")

    with path.open("rb") as handle:
        head = handle.read(1024)
    if b"%PDF-" not in head:
        raise ProcessingError("Generated output does not have a valid PDF signature.")

    try:
        with pymupdf.open(str(path)) as doc:
            is_encrypted = bool(doc.is_encrypted)
            needs_pass = bool(doc.needs_pass)
            if allow_encrypted:
                if not is_encrypted:
                    raise ProcessingError("Generated PDF was expected to be encrypted, but encryption is inactive.")
                if password and needs_pass and doc.authenticate(password) <= 0:
                    raise ProcessingError("Generated encrypted PDF could not be authenticated with configured password.")
            else:
                if is_encrypted or needs_pass:
                    raise ProcessingError("Generated PDF remains unexpectedly encrypted.")
            page_count = len(doc)
    except ProcessingError:
        raise
    except Exception as exc:
        raise ProcessingError("Generated PDF could not be parsed cleanly.") from exc

    if page_count < 1:
        raise ProcessingError("Generated PDF contains zero pages.")

    return {"page_count": page_count}


def validate_docx_artifact(path: Path) -> dict[str, int]:
    """Verify generated DOCX opens cleanly with python-docx."""
    if not path.is_file() or path.stat().st_size == 0:
        raise ProcessingError("Generated DOCX output is missing or empty.")
    try:
        with path.open("rb") as handle:
            doc = DocxDocument(handle)
            return {"paragraph_count": len(doc.paragraphs), "table_count": len(doc.tables)}
    except Exception as exc:
        raise ProcessingError("Generated DOCX output failed structural verification.") from exc


def validate_xlsx_artifact(path: Path) -> dict[str, object]:
    """Verify generated XLSX opens cleanly with openpyxl."""
    if not path.is_file() or path.stat().st_size == 0:
        raise ProcessingError("Generated XLSX output is missing or empty.")
    wb = None
    try:
        with path.open("rb") as handle:
            wb = openpyxl.load_workbook(handle, read_only=True, data_only=True)
            sheets = list(wb.sheetnames)
    except Exception as exc:
        raise ProcessingError("Generated XLSX output failed structural verification.") from exc
    finally:
        if wb is not None:
            wb.close()

    if not sheets:
        raise ProcessingError("Generated XLSX workbook contains zero worksheets.")
    return {"sheet_count": len(sheets), "sheet_names": sheets}


def validate_image_artifact(path: Path) -> dict[str, object]:
    """Verify generated PNG/JPG image is valid and non-empty."""
    if not path.is_file() or path.stat().st_size == 0:
        raise ProcessingError("Generated image output is missing or empty.")
    try:
        with Image.open(path) as img:
            img.verify()
        with Image.open(path) as img:
            return {"width": img.width, "height": img.height, "format": img.format}
    except Exception as exc:
        raise ProcessingError("Generated image output failed integrity verification.") from exc


def validate_text_artifact(path: Path) -> dict[str, int]:
    """Verify generated TXT/CSV file is readable UTF-8 text."""
    if not path.is_file():
        raise ProcessingError("Generated text output file is missing.")
    try:
        with path.open("r", encoding="utf-8") as handle:
            char_count = 0
            while chunk := handle.read(65536):
                char_count += len(chunk)
    except UnicodeDecodeError as exc:
        raise ProcessingError("Generated text output contains invalid UTF-8 bytes.") from exc
    return {"byte_size": path.stat().st_size, "character_count": char_count}


def validate_html_artifact(path: Path) -> dict[str, int]:
    """Verify generated HTML file is non-empty valid UTF-8 markup."""
    if not path.is_file() or path.stat().st_size == 0:
        raise ProcessingError("Generated HTML output is missing or empty.")
    try:
        head = ""
        char_count = 0
        with path.open("r", encoding="utf-8") as handle:
            while chunk := handle.read(65536):
                if len(head) < 4096:
                    head += chunk[: 4096 - len(head)]
                char_count += len(chunk)
    except UnicodeDecodeError as exc:
        raise ProcessingError("Generated HTML output contains invalid UTF-8 bytes.") from exc
    if "<" not in head:
        raise ProcessingError("Generated HTML output contains no HTML markup.")
    return {"byte_size": path.stat().st_size, "character_count": char_count}


def validate_svg_artifact(path: Path) -> dict[str, int]:
    """Verify generated SVG output is non-empty UTF-8 XML with <svg root."""
    if not path.is_file() or path.stat().st_size == 0:
        raise ProcessingError("Generated SVG output is missing or empty.")
    try:
        content = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ProcessingError("Generated SVG output contains invalid UTF-8 bytes.") from exc
    lowered = content.lower()
    if "<svg" not in lowered or "<script" in lowered:
        raise ProcessingError("Generated SVG output failed structural verification.")
    return {"byte_size": path.stat().st_size}


def validate_json_artifact(path: Path) -> dict[str, int]:
    """Verify generated JSON metadata file is non-empty valid JSON."""
    if not path.is_file() or path.stat().st_size == 0:
        raise ProcessingError("Generated JSON output is missing or empty.")
    try:
        json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ProcessingError("Generated JSON report is malformed.") from exc
    return {"byte_size": path.stat().st_size}


def validate_zip_artifact(path: Path) -> dict[str, object]:
    """Verify generated ZIP archive passes CRC check and has >=1 entry."""
    if not path.is_file() or path.stat().st_size == 0:
        raise ProcessingError("Generated ZIP archive is missing or empty.")
    try:
        with zipfile.ZipFile(path, "r") as zf:
            bad = zf.testzip()
            if bad is not None:
                raise ProcessingError("Generated ZIP archive contains a corrupted entry.")
            names = zf.namelist()
    except zipfile.BadZipFile as exc:
        raise ProcessingError("Generated ZIP archive is invalid.") from exc

    if not names:
        raise ProcessingError("Generated ZIP archive is empty.")
    return {"entry_count": len(names), "entries": names}


def validate_output_artifact(path: Path, output_format: str) -> dict[str, object]:
    """Dispatch output validation by canonical output format."""
    fmt = output_format.lower()
    if fmt == "pdf":
        return validate_pdf_artifact(path)
    if fmt == "docx":
        return validate_docx_artifact(path)
    if fmt == "xlsx":
        return validate_xlsx_artifact(path)
    if fmt in {"png", "jpg"}:
        return validate_image_artifact(path)
    if fmt in {"txt", "csv"}:
        return validate_text_artifact(path)
    if fmt == "html":
        return validate_html_artifact(path)
    if fmt == "svg":
        return validate_svg_artifact(path)
    if fmt == "json":
        return validate_json_artifact(path)
    if fmt == "zip":
        return validate_zip_artifact(path)

    if not path.is_file() or path.stat().st_size == 0:
        raise ProcessingError("Generated output file is missing or empty.")
    return {"byte_size": path.stat().st_size}
