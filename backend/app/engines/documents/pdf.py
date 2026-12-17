"""Pure-Python PDF processing operations: conversion, rendering, merge, split, compress, rotate, extract, security, and TXT-to-PDF."""

from __future__ import annotations

from contextlib import ExitStack
import html
import json
import re
import zipfile
from pathlib import Path
from typing import Any, BinaryIO, Callable

import pdf2docx
import pymupdf
from pypdf import PdfReader, PdfWriter

from app.core.exceptions import InvalidParametersError, ProcessingError
from app.core.security import ensure_within_directory
from app.engines.documents.validation import (
    validate_docx_artifact,
    validate_image_artifact,
    validate_pdf_artifact,
    validate_zip_artifact,
)
from app.utils.naming import build_output_filename

_RANGE_PART_RE = re.compile(r"^\s*(\d+)\s*(?:-\s*(\d+)\s*)?$")


def parse_page_ranges(range_expr: str, total_pages: int) -> list[tuple[int, int]]:
    """Parse 1-based inclusive range expressions like '1-3, 5, 7-8' and validate bounds."""
    if not range_expr or not range_expr.strip():
        raise InvalidParametersError("Parameter 'page_ranges' cannot be empty.")

    ranges: list[tuple[int, int]] = []
    for raw_part in range_expr.split(","):
        part = raw_part.strip()
        if not part:
            raise InvalidParametersError("Parameter 'page_ranges' contains an empty segment.")
        match = _RANGE_PART_RE.match(part)
        if not match:
            raise InvalidParametersError(
                f"Invalid page range syntax '{part}'. Use formats like '1-3' or '1-2, 4, 6-8'."
            )
        start = int(match.group(1))
        end = int(match.group(2)) if match.group(2) is not None else start
        if start < 1 or end < 1:
            raise InvalidParametersError("Page numbers must be >= 1.")
        if start > end:
            raise InvalidParametersError(f"Invalid inverted range '{start}-{end}'.")
        if end > total_pages:
            raise InvalidParametersError(
                f"Page {end} exceeds total document page count ({total_pages}).",
                details={"requested_end": end, "total_pages": total_pages},
            )
        ranges.append((start, end))

    if not ranges:
        raise InvalidParametersError("At least one valid page range must be specified.")
    return ranges


def expand_ranges_to_page_indices(ranges: list[tuple[int, int]]) -> list[int]:
    """Convert inclusive 1-based ranges into deduplicated ordered 0-based page indices."""
    seen: set[int] = set()
    indices: list[int] = []
    for start, end in ranges:
        for p in range(start - 1, end):
            if p not in seen:
                seen.add(p)
                indices.append(p)
    return indices


def parse_page_reorder_sequence(order_expr: str, total_pages: int) -> list[int]:
    """Parse ordered 1-based page indices allowing forward or reverse ranges (e.g. '3, 1-2' or '4-1')."""
    if not order_expr or not order_expr.strip():
        raise InvalidParametersError("Parameter 'page_order' cannot be empty.")

    indices: list[int] = []
    for raw_part in order_expr.split(","):
        part = raw_part.strip()
        if not part:
            raise InvalidParametersError("Parameter 'page_order' contains an empty segment.")
        match = _RANGE_PART_RE.match(part)
        if not match:
            raise InvalidParametersError(
                f"Invalid page order syntax '{part}'. Use formats like '3, 1, 2' or '5-1'."
            )
        start = int(match.group(1))
        end = int(match.group(2)) if match.group(2) is not None else start
        if start < 1 or end < 1 or start > total_pages or end > total_pages:
            raise InvalidParametersError(
                f"Page numbers must be between 1 and {total_pages}.",
                details={"total_pages": total_pages},
            )
        step = 1 if start <= end else -1
        for page_num in range(start, end + step, step):
            indices.append(page_num - 1)

    if not indices:
        raise InvalidParametersError("At least one page number must be provided in 'page_order'.")
    return indices


_UNSAFE_HTML_BLOCKS_RE = re.compile(
    r"<\s*(script|iframe|object|embed|applet|frame|frameset)\b[^>]*>.*?<\s*/\s*\1\s*>|<\s*(script|iframe|object|embed|base|meta)\b[^>]*\/?>",
    re.IGNORECASE | re.DOTALL,
)
_UNSAFE_URI_ATTR_RE = re.compile(
    r"""\b(src|href|action|poster|data)\s*=\s*(['"])\s*(?:https?:|ftp:|file:|javascript:|vbscript:|//)[^'"]*\2""",
    re.IGNORECASE,
)
_EVENT_HANDLER_RE = re.compile(r"""\bon[a-z]+\s*=\s*(?:(['"]).*?\1|[^\s>]+)""", re.IGNORECASE | re.DOTALL)
_CSS_EXTERNAL_URL_RE = re.compile(r"url\(\s*['\"]?\s*(?:https?:|ftp:|file:|//)[^)]*\)", re.IGNORECASE)


def _sanitize_html_for_static_pdf(raw_html: str) -> str:
    """Strip executable tags, inline event handlers, and external network/file URIs to prevent SSRF/LFI."""
    cleaned = _UNSAFE_HTML_BLOCKS_RE.sub("", raw_html)
    cleaned = _EVENT_HANDLER_RE.sub("", cleaned)
    cleaned = _UNSAFE_URI_ATTR_RE.sub(r'\1=""', cleaned)
    cleaned = _CSS_EXTERNAL_URL_RE.sub("none", cleaned)
    return cleaned


def _render_html_story_to_pdf(html_content: str, out_path: Path, mediabox: pymupdf.Rect, margin: float = 54.0) -> None:
    """Render static HTML into PDF via DocumentWriter in an isolated scope so Windows handles close cleanly."""
    where = mediabox + (margin, margin, -margin, -margin)
    story = pymupdf.Story(html_content)
    writer = pymupdf.DocumentWriter(str(out_path))
    try:
        story.write(writer, lambda _rect_num, _filled: (mediabox, where, None))
    finally:
        writer.close()
        del writer
        del story


class PdfOperations:
    """Implements PDF-to-DOCX, TXT, Images, merge, split, extract, compress, rotate, encrypt, decrypt, metadata, and TXT-to-PDF."""

    def __init__(self, max_pages_render: int = 100, max_merge_files: int = 20) -> None:
        self.max_pages_render = max_pages_render
        self.max_merge_files = max_merge_files

    def pdf_to_txt(self, input_path: Path, workdir: Path, original_name: str) -> tuple[Path, dict[str, Any]]:
        out_name = build_output_filename(original_name, "txt")
        out_path = workdir / out_name
        chunks: list[str] = []
        total_chars = 0

        try:
            with pymupdf.open(str(input_path)) as doc:
                page_count = len(doc)
                for idx, page in enumerate(doc, start=1):
                    text = page.get_text("text") or ""
                    total_chars += len(text.strip())
                    chunks.append(f"--- Page {idx} ---\n{text.rstrip()}\n")
        except Exception as exc:
            raise ProcessingError("Failed to extract text from PDF document.") from exc

        combined = "\n".join(chunks).strip() + "\n"
        out_path.write_text(combined, encoding="utf-8")
        meta = {
            "page_count": page_count,
            "extracted_characters": total_chars,
            "likely_scanned": total_chars == 0,
        }
        if total_chars == 0:
            meta["note"] = "No selectable text layer was found; the PDF may consist of scanned images."
        return out_path, meta

    def pdf_to_docx(self, input_path: Path, workdir: Path, original_name: str) -> tuple[Path, dict[str, Any]]:
        out_name = build_output_filename(original_name, "docx")
        out_path = workdir / out_name
        converter = None
        try:
            with pymupdf.open(str(input_path)) as doc:
                page_count = len(doc)
            converter = pdf2docx.Converter(str(input_path))
            converter.convert(str(out_path))
        except Exception as exc:
            raise ProcessingError("Failed to convert PDF to DOCX.") from exc
        finally:
            if converter is not None:
                converter.close()

        docx_meta = validate_docx_artifact(out_path)
        docx_meta["source_page_count"] = page_count
        docx_meta["caveat"] = (
            "PDF-to-DOCX reconstruction is best-effort; complex multi-column layouts, "
            "embedded vector graphics, or scanned pages may differ from the original PDF."
        )
        return out_path, docx_meta

    def pdf_to_images(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        image_format: str,
        dpi: int = 150,
        page_ranges: str | None = None,
        cancel_check=lambda: False,
    ) -> tuple[Path, str, str, dict[str, Any]]:
        """Render PDF pages to PNG or JPG. Returns (path, fmt, filename, metadata)."""
        fmt = image_format.lower()
        if fmt not in {"png", "jpg"}:
            raise InvalidParametersError("Image format must be 'png' or 'jpg'.")

        try:
            with pymupdf.open(str(input_path)) as doc:
                total_pages = len(doc)
                if page_ranges:
                    parsed = parse_page_ranges(page_ranges, total_pages)
                    page_indices = expand_ranges_to_page_indices(parsed)
                else:
                    page_indices = list(range(total_pages))

                if len(page_indices) > self.max_pages_render:
                    raise InvalidParametersError(
                        f"Requested {len(page_indices)} pages exceeds maximum render cap of {self.max_pages_render}.",
                        details={"requested_pages": len(page_indices), "max_pages_render": self.max_pages_render},
                    )

                rendered_dir = workdir / "rendered_pages"
                rendered_dir.mkdir(parents=True, exist_ok=True)
                rendered_paths: list[Path] = []
                zoom = dpi / 72.0
                matrix = pymupdf.Matrix(zoom, zoom)

                for page_idx in page_indices:
                    if cancel_check():
                        raise ProcessingError("Job cancelled during page rendering.")
                    page = doc.load_page(page_idx)
                    pix = page.get_pixmap(matrix=matrix, alpha=False)
                    img_path = rendered_dir / f"page_{page_idx + 1:04d}.{fmt}"
                    if fmt == "jpg":
                        pix.save(str(img_path), output="jpeg")
                    else:
                        pix.save(str(img_path))
                    validate_image_artifact(img_path)
                    rendered_paths.append(img_path)
        except (InvalidParametersError, ProcessingError):
            raise
        except Exception as exc:
            raise ProcessingError("Failed to render PDF pages to images.") from exc

        if len(rendered_paths) == 1:
            single_name = build_output_filename(original_name, fmt, suffix=f"_p{page_indices[0] + 1}")
            final_path = workdir / single_name
            rendered_paths[0].replace(final_path)
            return final_path, fmt, single_name, {
                "rendered_pages": [i + 1 for i in page_indices],
                "page_count": 1,
                "dpi": dpi,
                "archived": False,
            }

        zip_name = build_output_filename(original_name, "zip", suffix=f"_{fmt}_pages")
        zip_path = workdir / zip_name
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in rendered_paths:
                zf.write(item, arcname=item.name)

        validate_zip_artifact(zip_path)
        return zip_path, "zip", zip_name, {
            "rendered_pages": [i + 1 for i in page_indices],
            "page_count": len(rendered_paths),
            "image_format": fmt,
            "dpi": dpi,
            "archived": True,
            "files": [p.name for p in rendered_paths],
        }

    def pdf_merge(
        self,
        *,
        input_paths: list[Path],
        workdir: Path,
        original_name: str,
    ) -> tuple[Path, dict[str, Any]]:
        if len(input_paths) < 2:
            raise InvalidParametersError("PDF merge requires at least 2 input PDF files.")
        if len(input_paths) > self.max_merge_files:
            raise InvalidParametersError(
                f"Cannot merge more than {self.max_merge_files} PDFs in a single job."
            )

        out_name = build_output_filename(original_name, "pdf", suffix="_merged")
        out_path = ensure_within_directory(workdir, workdir / out_name)
        writer = PdfWriter()
        input_page_counts: list[int] = []

        try:
            with ExitStack() as stack:
                for pdf_path in input_paths:
                    in_handle = stack.enter_context(pdf_path.open("rb"))
                    reader = self._open_decrypted_pypdf_reader(
                        in_handle,
                        encrypted_message="Encrypted PDFs cannot be merged.",
                    )
                    count = len(reader.pages)
                    input_page_counts.append(count)
                    writer.append(reader)

                with out_path.open("wb") as handle:
                    writer.write(handle)
        except InvalidParametersError:
            raise
        except Exception as exc:
            raise ProcessingError("Failed to merge PDF documents.") from exc
        finally:
            writer.close()

        pdf_meta = validate_pdf_artifact(out_path)
        pdf_meta["merged_file_count"] = len(input_paths)
        pdf_meta["input_page_counts"] = input_page_counts
        return out_path, pdf_meta

    @staticmethod
    def _open_decrypted_pypdf_reader(
        in_handle: BinaryIO,
        *,
        encrypted_message: str,
    ) -> PdfReader:
        reader = PdfReader(in_handle)
        if reader.is_encrypted:
            raise InvalidParametersError(encrypted_message)
        return reader

    @staticmethod
    def _write_selected_pages(
        *,
        reader: PdfReader,
        indices: list[int],
        output_path: Path,
    ) -> dict[str, Any]:
        writer = PdfWriter()
        try:
            for idx in indices:
                writer.add_page(reader.pages[idx])
            with output_path.open("wb") as handle:
                writer.write(handle)
        finally:
            writer.close()
        return validate_pdf_artifact(output_path)

    def _run_pypdf_page_selection(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        suffix: str,
        encrypted_message: str,
        failure_message: str,
        selector_fn: Callable[[int], tuple[list[int], dict[str, Any]]],
    ) -> tuple[Path, dict[str, Any]]:
        """Read a decrypted PDF deterministically, copy selected 0-based pages, and validate output."""
        out_name = build_output_filename(original_name, "pdf", suffix=suffix)
        out_path = ensure_within_directory(workdir, workdir / out_name)

        try:
            with input_path.open("rb") as in_handle:
                reader = self._open_decrypted_pypdf_reader(in_handle, encrypted_message=encrypted_message)
                total_pages = len(reader.pages)
                indices, extra_meta = selector_fn(total_pages)
                meta = self._write_selected_pages(
                    reader=reader,
                    indices=indices,
                    output_path=out_path,
                )
        except InvalidParametersError:
            raise
        except ProcessingError:
            raise
        except Exception as exc:
            raise ProcessingError(failure_message) from exc

        meta["total_source_pages"] = total_pages
        meta.update(extra_meta)
        return out_path, meta

    @staticmethod
    def _decode_text_file(input_path: Path, *, error_label: str) -> tuple[str, str]:
        raw = input_path.read_bytes()
        for enc in ("utf-8-sig", "utf-8", "utf-16", "cp1252"):
            try:
                return raw.decode(enc), enc
            except UnicodeDecodeError:
                continue
        raise ProcessingError(f"Unable to decode {error_label} file encoding.")

    def pdf_split(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        page_ranges: str,
    ) -> tuple[Path, str, str, dict[str, Any]]:
        split_dir = ensure_within_directory(workdir, workdir / "split_outputs")
        split_dir.mkdir(parents=True, exist_ok=True)
        generated: list[tuple[Path, str]] = []

        try:
            with input_path.open("rb") as in_handle:
                reader = self._open_decrypted_pypdf_reader(
                    in_handle,
                    encrypted_message="Encrypted PDFs cannot be split.",
                )
                total_pages = len(reader.pages)
                ranges = parse_page_ranges(page_ranges, total_pages)
                for idx, (start, end) in enumerate(ranges, start=1):
                    range_label = f"p{start}" if start == end else f"p{start}-{end}"
                    part_path = ensure_within_directory(split_dir, split_dir / f"split_{idx:02d}_{range_label}.pdf")
                    self._write_selected_pages(
                        reader=reader,
                        indices=list(range(start - 1, end)),
                        output_path=part_path,
                    )
                    generated.append((part_path, range_label))
        except InvalidParametersError:
            raise
        except ProcessingError:
            raise
        except Exception as exc:
            raise ProcessingError("Failed to split PDF document.") from exc

        if len(generated) == 1:
            part_path, range_label = generated[0]
            out_name = build_output_filename(original_name, "pdf", suffix=f"_{range_label}")
            final_path = ensure_within_directory(workdir, workdir / out_name)
            part_path.replace(final_path)
            return final_path, "pdf", out_name, {
                "total_source_pages": total_pages,
                "ranges": [f"{s}-{e}" for s, e in ranges],
                "output_count": 1,
                "archived": False,
            }

        zip_name = build_output_filename(original_name, "zip", suffix="_split")
        zip_path = ensure_within_directory(workdir, workdir / zip_name)
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for part_path, _ in generated:
                zf.write(part_path, arcname=part_path.name)

        validate_zip_artifact(zip_path)
        return zip_path, "zip", zip_name, {
            "total_source_pages": total_pages,
            "ranges": [f"{s}-{e}" for s, e in ranges],
            "output_count": len(generated),
            "archived": True,
            "files": [p.name for p, _ in generated],
        }

    def pdf_extract_pages(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        page_ranges: str,
    ) -> tuple[Path, dict[str, Any]]:
        """Extract specified 1-based pages/ranges into a single new PDF document."""
        def _select(total_pages: int) -> tuple[list[int], dict[str, Any]]:
            ranges = parse_page_ranges(page_ranges, total_pages)
            indices = expand_ranges_to_page_indices(ranges)
            return indices, {
                "extracted_pages": [i + 1 for i in indices],
                "output_page_count": len(indices),
            }

        return self._run_pypdf_page_selection(
            input_path=input_path,
            workdir=workdir,
            original_name=original_name,
            suffix="_extracted",
            encrypted_message="Encrypted PDFs cannot have pages extracted before decryption.",
            failure_message="Failed to extract pages from PDF document.",
            selector_fn=_select,
        )

    def pdf_rotate(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        angle: int,
        page_ranges: str | None = None,
    ) -> tuple[Path, dict[str, Any]]:
        """Rotate all or selected PDF pages clockwise by 90, 180, or 270 degrees."""
        if angle not in {90, 180, 270}:
            raise InvalidParametersError("Parameter 'angle' must be 90, 180, or 270.")

        out_name = build_output_filename(original_name, "pdf", suffix=f"_rot{angle}")
        out_path = workdir / out_name

        try:
            with pymupdf.open(str(input_path)) as doc:
                if doc.is_encrypted or doc.needs_pass:
                    raise InvalidParametersError("Encrypted PDFs must be decrypted before rotating pages.")
                total_pages = len(doc)
                if page_ranges:
                    ranges = parse_page_ranges(page_ranges, total_pages)
                    target_indices = expand_ranges_to_page_indices(ranges)
                else:
                    target_indices = list(range(total_pages))

                for idx in target_indices:
                    page = doc.load_page(idx)
                    page.set_rotation((page.rotation + angle) % 360)

                doc.save(str(out_path), deflate=True)
        except InvalidParametersError:
            raise
        except Exception as exc:
            raise ProcessingError("Failed to rotate PDF pages.") from exc

        meta = validate_pdf_artifact(out_path)
        meta.update({
            "angle": angle,
            "rotated_pages": [i + 1 for i in target_indices],
            "total_pages": total_pages,
        })
        return out_path, meta

    def pdf_compress(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        profile: str = "medium",
    ) -> tuple[Path, dict[str, Any]]:
        """Compress PDF streams and/or embedded raster images using configurable profiles."""
        chosen_profile = profile.lower().strip()
        if chosen_profile not in {"low", "medium", "high"}:
            raise InvalidParametersError("Parameter 'profile' must be 'low', 'medium', or 'high'.")

        original_size = input_path.stat().st_size
        out_name = build_output_filename(original_name, "pdf", suffix="_compressed")
        out_path = workdir / out_name

        try:
            with pymupdf.open(str(input_path)) as doc:
                if doc.is_encrypted or doc.needs_pass:
                    raise InvalidParametersError("Encrypted PDFs must be decrypted before compression.")

                if chosen_profile == "medium":
                    doc.rewrite_images(dpi_threshold=180, dpi_target=150, quality=80)
                    garbage_level = 4
                elif chosen_profile == "high":
                    doc.rewrite_images(dpi_threshold=120, dpi_target=96, quality=60)
                    garbage_level = 4
                else:
                    # Low profile avoids lossy raster re-encoding; applies object deduplication + deflate
                    garbage_level = 3

                doc.save(
                    str(out_path),
                    garbage=garbage_level,
                    deflate=True,
                    deflate_images=True,
                    deflate_fonts=True,
                    clean=True,
                )
        except InvalidParametersError:
            raise
        except Exception as exc:
            raise ProcessingError("Failed to compress PDF document.") from exc

        meta = validate_pdf_artifact(out_path)
        compressed_size = out_path.stat().st_size
        reduction_bytes = original_size - compressed_size
        reduction_percent = round((reduction_bytes / original_size) * 100.0, 2) if original_size > 0 else 0.0

        meta.update({
            "profile": chosen_profile,
            "original_size_bytes": original_size,
            "compressed_size_bytes": compressed_size,
            "size_reduction_bytes": reduction_bytes,
            "reduction_percent": reduction_percent,
            "caveat": (
                "Profile 'low' uses lossless deflate and object cleanup only; 'medium' and 'high' "
                "downsample and JPEG-recompress raster images (lossy). Text-only or already-compressed "
                "PDFs may show minimal reduction."
            ),
        })
        return out_path, meta

    def pdf_encrypt(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        user_password: str,
        owner_password: str | None = None,
        encryption_level: str = "aes256",
    ) -> tuple[Path, dict[str, Any]]:
        """Protect a PDF with AES password encryption."""
        if not user_password or len(user_password) > 128:
            raise InvalidParametersError("Parameter 'user_password' must be between 1 and 128 characters.")
        effective_owner = owner_password if owner_password else user_password
        if len(effective_owner) > 128:
            raise InvalidParametersError("Parameter 'owner_password' must not exceed 128 characters.")

        level = encryption_level.lower().strip()
        if level == "aes256":
            enc_method = pymupdf.PDF_ENCRYPT_AES_256
        elif level == "aes128":
            enc_method = pymupdf.PDF_ENCRYPT_AES_128
        else:
            raise InvalidParametersError("Parameter 'encryption_level' must be 'aes256' or 'aes128'.")

        out_name = build_output_filename(original_name, "pdf", suffix="_protected")
        out_path = workdir / out_name

        try:
            with pymupdf.open(str(input_path)) as doc:
                if doc.is_encrypted or doc.needs_pass:
                    raise InvalidParametersError("PDF is already password-protected; decrypt it first.")
                perms = pymupdf.PDF_PERM_PRINT | pymupdf.PDF_PERM_COPY | pymupdf.PDF_PERM_ACCESSIBILITY
                doc.save(
                    str(out_path),
                    encryption=enc_method,
                    user_pw=user_password,
                    owner_pw=effective_owner,
                    permissions=perms,
                )
        except InvalidParametersError:
            raise
        except Exception as exc:
            raise ProcessingError("Failed to encrypt PDF document.") from exc

        meta = validate_pdf_artifact(out_path, allow_encrypted=True, password=user_password)
        meta.update({
            "encrypted": True,
            "encryption_level": level,
        })
        return out_path, meta

    def pdf_decrypt(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        password: str,
    ) -> tuple[Path, dict[str, Any]]:
        """Decrypt a password-protected PDF using the user-supplied password."""
        if not password or len(password) > 128:
            raise InvalidParametersError("Parameter 'password' must be between 1 and 128 characters.")

        out_name = build_output_filename(original_name, "pdf", suffix="_decrypted")
        out_path = workdir / out_name

        try:
            with pymupdf.open(str(input_path)) as doc:
                if not (doc.is_encrypted or doc.needs_pass):
                    raise InvalidParametersError("This PDF is not password-protected.")
                if doc.needs_pass and doc.authenticate(password) <= 0:
                    raise InvalidParametersError("Incorrect PDF password provided; decryption failed.")
                doc.save(str(out_path), encryption=pymupdf.PDF_ENCRYPT_NONE)
        except InvalidParametersError:
            raise
        except Exception as exc:
            raise ProcessingError("Failed to decrypt PDF document.") from exc

        meta = validate_pdf_artifact(out_path, allow_encrypted=False)
        meta["decrypted"] = True
        return out_path, meta

    def txt_to_pdf(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        page_size: str = "a4",
        font_size: int = 11,
        monospace: bool = False,
    ) -> tuple[Path, dict[str, Any]]:
        """Convert a plain-text (.txt) file into a paginated PDF document."""
        chosen_size = page_size.lower().strip()
        if chosen_size not in {"a4", "letter"}:
            raise InvalidParametersError("Parameter 'page_size' must be 'a4' or 'letter'.")
        if font_size < 8 or font_size > 24:
            raise InvalidParametersError("Parameter 'font_size' must be between 8 and 24.")

        decoded, encoding_used = self._decode_text_file(input_path, error_label="text")

        normalized = decoded.replace("\r\n", "\n").replace("\r", "\n")
        out_name = build_output_filename(original_name, "pdf")
        out_path = ensure_within_directory(workdir, workdir / out_name)
        mediabox = pymupdf.paper_rect(chosen_size)
        margin = 54  # 0.75 inch
        where = mediabox + (margin, margin, -margin, -margin)
        font_family = "monospace" if monospace else "sans-serif"

        try:
            if not normalized.strip():
                doc = pymupdf.open()
                doc.new_page(width=mediabox.width, height=mediabox.height)
                doc.save(str(out_path), deflate=True)
                doc.close()
            else:
                escaped = html.escape(normalized)
                html_doc = (
                    "<html><body>"
                    f"<pre style='font-family: {font_family}; font-size: {font_size}pt; "
                    "line-height: 1.45; white-space: pre-wrap; overflow-wrap: break-word; margin: 0;'>"
                    f"{escaped}</pre></body></html>"
                )
                _render_html_story_to_pdf(html_doc, out_path, mediabox, margin=margin)

                # Guard against empty page output on unusual whitespace-only HTML
                with pymupdf.open(str(out_path)) as check_doc:
                    if len(check_doc) == 0:
                        blank = pymupdf.open()
                        blank.new_page(width=mediabox.width, height=mediabox.height)
                        blank.save(str(out_path), deflate=True)
                        blank.close()
        except Exception as exc:
            raise ProcessingError("Failed to render TXT content to PDF.") from exc

        meta = validate_pdf_artifact(out_path)
        meta.update({
            "source_encoding": encoding_used,
            "page_size": chosen_size,
            "font_size": font_size,
            "monospace": monospace,
            "line_count": len(normalized.splitlines()),
            "character_count": len(normalized),
        })
        return out_path, meta

    def pdf_metadata(self, input_path: Path, workdir: Path, original_name: str) -> tuple[Path, dict[str, Any]]:
        out_name = build_output_filename(original_name, "json", suffix="_metadata")
        out_path = workdir / out_name

        try:
            with pymupdf.open(str(input_path)) as doc:
                first_page_rect = doc[0].rect if len(doc) > 0 else None
                toc = doc.get_toc() or []
                raw_meta = doc.metadata or {}
                report: dict[str, Any] = {
                    "filename": original_name,
                    "page_count": len(doc),
                    "is_encrypted": bool(doc.is_encrypted or doc.needs_pass),
                    "pdf_version": raw_meta.get("format") or None,
                    "bookmark_count": len(toc),
                    "first_page_dimensions_pt": (
                        {"width": round(first_page_rect.width, 2), "height": round(first_page_rect.height, 2)}
                        if first_page_rect is not None
                        else None
                    ),
                    "document_info": {
                        k: v for k, v in raw_meta.items() if v is not None and str(v).strip() != ""
                    },
                }
        except Exception as exc:
            raise ProcessingError("Failed to inspect PDF metadata.") from exc

        out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        return out_path, report

    def pdf_page_numbers(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        position: str = "bottom_center",
        number_format: str = "n_of_total",
        start_number: int = 1,
        font_size: int = 10,
        page_ranges: str | None = None,
    ) -> tuple[Path, dict[str, Any]]:
        pos = position.lower().strip()
        if pos not in {"bottom_center", "bottom_right", "bottom_left", "top_center", "top_right", "top_left"}:
            raise InvalidParametersError("Invalid 'position' for PDF page numbers.")
        fmt = number_format.lower().strip()
        if fmt not in {"number", "n_of_total", "page_n_of_total"}:
            raise InvalidParametersError("Parameter 'number_format' must be 'number', 'n_of_total', or 'page_n_of_total'.")
        if start_number < 1:
            raise InvalidParametersError("Parameter 'start_number' must be >= 1.")
        if font_size < 6 or font_size > 36:
            raise InvalidParametersError("Parameter 'font_size' must be between 6 and 36.")

        out_name = build_output_filename(original_name, "pdf", suffix="_numbered")
        out_path = workdir / out_name

        try:
            with pymupdf.open(str(input_path)) as doc:
                if doc.is_encrypted or doc.needs_pass:
                    raise InvalidParametersError("Encrypted PDFs must be decrypted before adding page numbers.")
                total_pages = len(doc)
                if page_ranges:
                    indices = expand_ranges_to_page_indices(parse_page_ranges(page_ranges, total_pages))
                else:
                    indices = list(range(total_pages))

                total_display = start_number + total_pages - 1
                margin_x = 36.0
                margin_y = 26.0
                for idx in indices:
                    page = doc.load_page(idx)
                    rect = page.rect
                    num_val = start_number + idx
                    if fmt == "number":
                        label = str(num_val)
                    elif fmt == "page_n_of_total":
                        label = f"Page {num_val} of {total_display}"
                    else:
                        label = f"{num_val} / {total_display}"

                    text_w = pymupdf.get_text_length(label, fontname="helv", fontsize=font_size)
                    if pos.endswith("_left"):
                        x = margin_x
                    elif pos.endswith("_right"):
                        x = max(margin_x, rect.width - margin_x - text_w)
                    else:
                        x = max(margin_x, (rect.width - text_w) / 2.0)

                    if pos.startswith("top_"):
                        y = margin_y + font_size
                    else:
                        y = max(margin_y, rect.height - margin_y)

                    page.insert_text(
                        (x, y),
                        label,
                        fontname="helv",
                        fontsize=font_size,
                        color=(0.25, 0.25, 0.25),
                    )
                doc.save(str(out_path), deflate=True)
        except InvalidParametersError:
            raise
        except Exception as exc:
            raise ProcessingError("Failed to add page numbers to PDF.") from exc

        meta = validate_pdf_artifact(out_path)
        meta.update({
            "numbered_pages": [i + 1 for i in indices],
            "position": pos,
            "number_format": fmt,
            "start_number": start_number,
        })
        return out_path, meta

    def pdf_watermark(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        text: str,
        position: str = "diagonal",
        opacity: float = 0.25,
        font_size: int = 42,
        page_ranges: str | None = None,
    ) -> tuple[Path, dict[str, Any]]:
        clean_text = (text or "").strip()
        if not clean_text or len(clean_text) > 120:
            raise InvalidParametersError("Watermark 'text' must be between 1 and 120 characters.")
        pos = position.lower().strip()
        if pos not in {"diagonal", "center", "header", "footer"}:
            raise InvalidParametersError("Parameter 'position' must be 'diagonal', 'center', 'header', or 'footer'.")
        if opacity < 0.05 or opacity > 1.0:
            raise InvalidParametersError("Parameter 'opacity' must be between 0.05 and 1.0.")
        if font_size < 10 or font_size > 96:
            raise InvalidParametersError("Parameter 'font_size' must be between 10 and 96.")

        out_name = build_output_filename(original_name, "pdf", suffix="_watermarked")
        out_path = workdir / out_name

        try:
            with pymupdf.open(str(input_path)) as doc:
                if doc.is_encrypted or doc.needs_pass:
                    raise InvalidParametersError("Encrypted PDFs must be decrypted before watermarking.")
                total_pages = len(doc)
                if page_ranges:
                    indices = expand_ranges_to_page_indices(parse_page_ranges(page_ranges, total_pages))
                else:
                    indices = list(range(total_pages))

                for idx in indices:
                    page = doc.load_page(idx)
                    rect = page.rect
                    effective_size = float(font_size)
                    text_w = pymupdf.get_text_length(clean_text, fontname="helv", fontsize=effective_size)
                    max_w = max(80.0, rect.width - 64.0)
                    if pos in {"header", "footer"} and text_w > max_w:
                        effective_size = max(10.0, effective_size * (max_w / text_w))
                        text_w = pymupdf.get_text_length(clean_text, fontname="helv", fontsize=effective_size)

                    shape = page.new_shape()
                    if pos == "diagonal":
                        pivot = pymupdf.Point(rect.width / 2.0, rect.height / 2.0)
                        origin = pymupdf.Point(pivot.x - text_w / 2.0, pivot.y + effective_size * 0.35)
                        shape.insert_text(
                            origin,
                            clean_text,
                            fontname="helv",
                            fontsize=effective_size,
                            color=(0.35, 0.35, 0.35),
                            morph=(pivot, pymupdf.Matrix(-45)),
                        )
                    elif pos == "center":
                        origin = pymupdf.Point((rect.width - text_w) / 2.0, rect.height / 2.0)
                        shape.insert_text(origin, clean_text, fontname="helv", fontsize=effective_size, color=(0.35, 0.35, 0.35))
                    elif pos == "header":
                        origin = pymupdf.Point(max(32.0, (rect.width - text_w) / 2.0), 28.0 + effective_size * 0.8)
                        shape.insert_text(origin, clean_text, fontname="helv", fontsize=effective_size, color=(0.35, 0.35, 0.35))
                    else:
                        origin = pymupdf.Point(max(32.0, (rect.width - text_w) / 2.0), max(32.0, rect.height - 24.0))
                        shape.insert_text(origin, clean_text, fontname="helv", fontsize=effective_size, color=(0.35, 0.35, 0.35))

                    shape.finish(fill_opacity=opacity)
                    shape.commit(overlay=True)
                doc.save(str(out_path), deflate=True)
        except InvalidParametersError:
            raise
        except Exception as exc:
            raise ProcessingError("Failed to apply watermark to PDF.") from exc

        meta = validate_pdf_artifact(out_path)
        meta.update({
            "watermarked_pages": [i + 1 for i in indices],
            "position": pos,
            "opacity": opacity,
        })
        return out_path, meta

    def pdf_reorder_pages(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        page_order: str,
    ) -> tuple[Path, dict[str, Any]]:
        """Reorder (or omit/duplicate) PDF pages according to an explicit 1-based page sequence."""
        def _select(total_pages: int) -> tuple[list[int], dict[str, Any]]:
            indices = parse_page_reorder_sequence(page_order, total_pages)
            return indices, {"page_order": [i + 1 for i in indices]}

        return self._run_pypdf_page_selection(
            input_path=input_path,
            workdir=workdir,
            original_name=original_name,
            suffix="_reordered",
            encrypted_message="Encrypted PDFs must be decrypted before reordering pages.",
            failure_message="Failed to reorder PDF pages.",
            selector_fn=_select,
        )

    def pdf_extract_images(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        max_images: int = 500,
        max_total_bytes: int = 200 * 1024 * 1024,
    ) -> tuple[Path, str, str, dict[str, Any]]:
        img_dir = workdir / "extracted_images"
        img_dir.mkdir(parents=True, exist_ok=True)
        seen_xrefs: set[int] = set()
        extracted: list[tuple[Path, str]] = []
        total_bytes = 0

        try:
            with pymupdf.open(str(input_path)) as doc:
                if doc.is_encrypted or doc.needs_pass:
                    raise InvalidParametersError("Encrypted PDFs must be decrypted before extracting images.")
                for page_idx in range(len(doc)):
                    for img_info in doc.get_page_images(page_idx, full=True):
                        xref = int(img_info[0])
                        if xref in seen_xrefs:
                            continue
                        seen_xrefs.add(xref)
                        if len(extracted) >= max_images:
                            raise InvalidParametersError(f"PDF exceeds maximum extractable image limit ({max_images}).")

                        info = doc.extract_image(xref)
                        if not info or not info.get("image"):
                            continue
                        raw_bytes: bytes = info["image"]
                        raw_ext = (info.get("ext") or "png").lower()
                        norm_ext = "jpg" if raw_ext == "jpeg" else raw_ext

                        # Convert non-web raster formats (e.g. jpx/jb2/ppm) cleanly to PNG via Pillow
                        if norm_ext not in {"png", "jpg"}:
                            import io
                            from PIL import Image

                            with Image.open(io.BytesIO(raw_bytes)) as pil_img:
                                buf = io.BytesIO()
                                pil_img.save(buf, format="PNG")
                                raw_bytes = buf.getvalue()
                            norm_ext = "png"

                        total_bytes += len(raw_bytes)
                        if total_bytes > max_total_bytes:
                            raise InvalidParametersError("Extracted images exceed configured uncompressed archive limit.")

                        out_item = img_dir / f"image_{len(extracted) + 1:03d}_p{page_idx + 1}.{norm_ext}"
                        out_item.write_bytes(raw_bytes)
                        validate_image_artifact(out_item)
                        extracted.append((out_item, norm_ext))
        except InvalidParametersError:
            raise
        except Exception as exc:
            raise ProcessingError("Failed to extract embedded images from PDF.") from exc

        if not extracted:
            raise InvalidParametersError("This PDF does not contain any extractable embedded raster images.")

        if len(extracted) == 1:
            only_path, only_ext = extracted[0]
            out_name = build_output_filename(original_name, only_ext, suffix="_image")
            final_path = workdir / out_name
            only_path.replace(final_path)
            return final_path, only_ext, out_name, {
                "image_count": 1,
                "archived": False,
                "formats": [only_ext],
            }

        zip_name = build_output_filename(original_name, "zip", suffix="_images")
        zip_path = workdir / zip_name
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item_path, _ in extracted:
                zf.write(item_path, arcname=item_path.name)

        validate_zip_artifact(zip_path)
        return zip_path, "zip", zip_name, {
            "image_count": len(extracted),
            "archived": True,
            "files": [p.name for p, _ in extracted],
        }

    def pdf_to_html(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
    ) -> tuple[Path, dict[str, Any]]:
        out_name = build_output_filename(original_name, "html")
        out_path = workdir / out_name
        sections: list[str] = []

        try:
            with pymupdf.open(str(input_path)) as doc:
                if doc.is_encrypted or doc.needs_pass:
                    raise InvalidParametersError("Encrypted PDFs must be decrypted before HTML export.")
                page_count = len(doc)
                for idx, page in enumerate(doc, start=1):
                    page_html = page.get_text("html") or ""
                    sections.append(
                        f'<section class="pdf-page" data-page="{idx}">\n'
                        f'<div class="page-label">Page {idx}</div>\n'
                        f"{page_html}\n</section>"
                    )
        except InvalidParametersError:
            raise
        except Exception as exc:
            raise ProcessingError("Failed to convert PDF content to HTML.") from exc

        escaped_title = html.escape(original_name)
        doc_html = (
            "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n"
            "<meta charset=\"UTF-8\" />\n"
            f"<title>{escaped_title}</title>\n"
            "<style>body{font-family:system-ui,sans-serif;max-width:960px;margin:2rem auto;padding:0 1rem;background:#f7f7f9;color:#1b1b1f;}"
            ".pdf-page{background:#fff;padding:1.5rem;margin-bottom:1.5rem;border:1px solid #ddd;border-radius:6px;overflow-x:auto;}"
            ".page-label{font-size:0.8rem;color:#666;border-bottom:1px solid #eee;margin-bottom:1rem;padding-bottom:0.25rem;}</style>\n"
            "</head>\n<body>\n"
            + "\n".join(sections)
            + "\n</body>\n</html>\n"
        )
        out_path.write_text(doc_html, encoding="utf-8")
        return out_path, {"page_count": page_count, "character_count": len(doc_html)}

    def html_to_pdf(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        page_size: str = "a4",
    ) -> tuple[Path, dict[str, Any]]:
        chosen_size = page_size.lower().strip()
        if chosen_size not in {"a4", "letter"}:
            raise InvalidParametersError("Parameter 'page_size' must be 'a4' or 'letter'.")

        decoded, _ = self._decode_text_file(input_path, error_label="HTML")

        sanitized = _sanitize_html_for_static_pdf(decoded)
        out_name = build_output_filename(original_name, "pdf")
        out_path = ensure_within_directory(workdir, workdir / out_name)
        mediabox = pymupdf.paper_rect(chosen_size)

        try:
            if not sanitized.strip():
                blank = pymupdf.open()
                blank.new_page(width=mediabox.width, height=mediabox.height)
                blank.save(str(out_path), deflate=True)
                blank.close()
            else:
                _render_html_story_to_pdf(sanitized, out_path, mediabox, margin=48.0)
                with pymupdf.open(str(out_path)) as check_doc:
                    if len(check_doc) == 0:
                        blank = pymupdf.open()
                        blank.new_page(width=mediabox.width, height=mediabox.height)
                        blank.save(str(out_path), deflate=True)
                        blank.close()
        except Exception as exc:
            raise ProcessingError("Failed to render HTML document to PDF.") from exc

        meta = validate_pdf_artifact(out_path)
        meta.update({"page_size": chosen_size, "sanitized_external_refs": True})
        return out_path, meta
