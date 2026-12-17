"""Spreadsheet (XLSX/CSV) and Word (DOCX) processing operations."""

from __future__ import annotations

import codecs
import csv
import io
import json
import re
import shutil
import zipfile
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.utils import get_column_letter
from docx import Document as DocxDocument
from pptx import Presentation

from app.core.exceptions import InvalidParametersError, ProcessingError
from app.engines.documents.validation import validate_xlsx_artifact, validate_zip_artifact
from app.utils.naming import build_output_filename, sanitize_display_filename

_INVALID_SHEET_CHARS_RE = re.compile(r"[\[\]:*?/\\]")
_NUMERIC_INT_RE = re.compile(r"^-?(?:0|[1-9][0-9]*)$")
_NUMERIC_FLOAT_RE = re.compile(r"^-?(?:0|[1-9][0-9]*)\.[0-9]+$")


def _inject_xlsx_sheet_dimension(xlsx_path: Path, *, row_count: int, max_cols: int) -> None:
    """Insert OpenXML <dimension> tag in streaming mode so openpyxl read_only=True reports max_row/max_column."""
    ref = f"A1:{get_column_letter(max_cols)}{row_count}" if (row_count > 0 and max_cols > 0) else "A1"
    dim_tag = f'<dimension ref="{ref}"/>'.encode("utf-8")
    tmp_path = xlsx_path.with_suffix(".dim.xlsx")
    try:
        with zipfile.ZipFile(xlsx_path, "r") as zin, zipfile.ZipFile(
            tmp_path, "w", compression=zipfile.ZIP_DEFLATED
        ) as zout:
            for item in zin.infolist():
                with zin.open(item.filename, "r") as src, zout.open(item.filename, "w") as dst:
                    if item.filename == "xl/worksheets/sheet1.xml":
                        head = src.read(4096)
                        if b"<dimension " not in head and b"<sheetViews>" in head:
                            head = head.replace(b"<sheetViews>", dim_tag + b"<sheetViews>", 1)
                        dst.write(head)
                    shutil.copyfileobj(src, dst, 65536)
        tmp_path.replace(xlsx_path)
    finally:
        tmp_path.unlink(missing_ok=True)


def _coerce_csv_cell(raw: str) -> str | int | float:
    """Convert plain numeric strings to int/float while preserving leading-zero identifiers as text."""
    stripped = raw.strip()
    if not stripped:
        return ""
    if _NUMERIC_INT_RE.match(stripped):
        try:
            return int(stripped)
        except ValueError:
            return raw
    if _NUMERIC_FLOAT_RE.match(stripped):
        try:
            val = float(stripped)
            if val == float("inf") or val == float("-inf"):
                return raw
            return val
        except ValueError:
            return raw
    return raw


def _sanitize_excel_sheet_name(name: str | None) -> str:
    cleaned = _INVALID_SHEET_CHARS_RE.sub("_", (name or "Sheet1").strip())
    cleaned = cleaned.strip("'")[:31]
    return cleaned or "Sheet1"


class OfficeDocumentOperations:
    """Implements XLSX/CSV and DOCX utilities without external dependencies."""

    def xlsx_to_csv(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        sheet_name: str | None = None,
    ) -> tuple[Path, str, str, dict[str, Any]]:
        wb = None
        try:
            with input_path.open("rb") as handle:
                wb = openpyxl.load_workbook(handle, read_only=True, data_only=True)
                all_sheets = list(wb.sheetnames)
                if not all_sheets:
                    raise ProcessingError("Workbook contains zero worksheets.")

                if sheet_name:
                    if sheet_name not in all_sheets:
                        raise InvalidParametersError(
                            f"Worksheet '{sheet_name}' does not exist.",
                            details={"available_sheets": all_sheets},
                        )
                    target_sheets = [sheet_name]
                else:
                    target_sheets = all_sheets

                csv_dir = workdir / "csv_sheets"
                csv_dir.mkdir(parents=True, exist_ok=True)
                generated: list[tuple[Path, str, int]] = []

                for idx, sname in enumerate(target_sheets, start=1):
                    ws = wb[sname]
                    safe_sheet = sanitize_display_filename(sname, fallback=f"sheet_{idx}").replace(" ", "_")
                    csv_path = csv_dir / f"{idx:02d}_{safe_sheet}.csv"
                    row_count = 0
                    with csv_path.open("w", encoding="utf-8", newline="") as out_handle:
                        writer = csv.writer(out_handle, lineterminator="\n")
                        for row in ws.iter_rows(values_only=True):
                            writer.writerow(["" if cell is None else cell for cell in row])
                            row_count += 1
                    generated.append((csv_path, sname, row_count))
        except (InvalidParametersError, ProcessingError):
            raise
        except Exception as exc:
            raise ProcessingError("Failed to export XLSX workbook to CSV.") from exc
        finally:
            if wb is not None:
                wb.close()

        if len(generated) == 1:
            csv_path, sname, row_count = generated[0]
            out_name = build_output_filename(original_name, "csv")
            final_path = workdir / out_name
            csv_path.replace(final_path)
            return final_path, "csv", out_name, {
                "exported_sheets": [sname],
                "row_count": row_count,
                "archived": False,
            }

        zip_name = build_output_filename(original_name, "zip", suffix="_csv_sheets")
        zip_path = workdir / zip_name
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for csv_path, _, _ in generated:
                zf.write(csv_path, arcname=csv_path.name)

        validate_zip_artifact(zip_path)
        return zip_path, "zip", zip_name, {
            "exported_sheets": [s for _, s, _ in generated],
            "sheet_count": len(generated),
            "archived": True,
            "files": [p.name for p, _, _ in generated],
        }

    def csv_to_xlsx(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        sheet_name: str | None = None,
        delimiter: str | None = None,
    ) -> tuple[Path, dict[str, Any]]:
        with input_path.open("rb") as h_probe:
            sample_bytes = h_probe.read(65536)

        is_small = len(sample_bytes) < 65536
        encoding = "utf-8"
        sample_text = ""
        for enc in ("utf-8-sig", "utf-8", "utf-16", "cp1252"):
            try:
                sample_text = codecs.getincrementaldecoder(enc)("strict").decode(sample_bytes, final=is_small)
                encoding = enc
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ProcessingError("Unable to decode CSV text encoding.")

        chosen_delimiter = delimiter
        if not chosen_delimiter:
            try:
                dialect = csv.Sniffer().sniff(sample_text[:8192], delimiters=",;\t|")
                chosen_delimiter = dialect.delimiter
            except csv.Error:
                chosen_delimiter = ","
        elif chosen_delimiter == "\\t":
            chosen_delimiter = "\t"

        target_sheet = _sanitize_excel_sheet_name(sheet_name)
        out_name = build_output_filename(original_name, "xlsx")
        out_path = workdir / out_name

        wb = openpyxl.Workbook(write_only=True)
        ws = wb.create_sheet(title=target_sheet)

        row_count = 0
        max_cols = 0
        try:
            with input_path.open("r", encoding=encoding, errors="strict", newline="") as handle:
                reader = csv.reader(handle, delimiter=chosen_delimiter)
                for row in reader:
                    converted_row = [_coerce_csv_cell(cell) for cell in row]
                    ws.append(converted_row)
                    row_count += 1
                    max_cols = max(max_cols, len(converted_row))
            wb.save(str(out_path))
        except Exception as exc:
            raise ProcessingError("Failed to convert CSV into XLSX workbook.") from exc
        finally:
            wb.close()

        _inject_xlsx_sheet_dimension(out_path, row_count=row_count, max_cols=max_cols)

        meta = validate_xlsx_artifact(out_path)
        meta.update({
            "row_count": row_count,
            "column_count": max_cols,
            "delimiter": chosen_delimiter,
            "sheet_name": target_sheet,
        })
        return out_path, meta

    def xlsx_metadata(self, input_path: Path, workdir: Path, original_name: str) -> tuple[Path, dict[str, Any]]:
        out_name = build_output_filename(original_name, "json", suffix="_metadata")
        out_path = workdir / out_name
        wb = None
        try:
            with input_path.open("rb") as handle:
                wb = openpyxl.load_workbook(handle, read_only=True, data_only=True)
                worksheets: list[dict[str, Any]] = []
                for sname in wb.sheetnames:
                    ws = wb[sname]
                    worksheets.append({
                        "name": sname,
                        "sheet_state": ws.sheet_state,
                        "max_row": ws.max_row,
                        "max_column": ws.max_column,
                    })
                props = wb.properties
                report: dict[str, Any] = {
                    "filename": original_name,
                    "sheet_count": len(worksheets),
                    "sheet_names": list(wb.sheetnames),
                    "worksheets": worksheets,
                    "document_properties": {
                        "title": (props.title or "").strip() or None,
                        "creator": (props.creator or "").strip() or None,
                        "last_modified_by": (props.lastModifiedBy or "").strip() or None,
                        "created": props.created.isoformat() if props.created else None,
                        "modified": props.modified.isoformat() if props.modified else None,
                    },
                }
        except Exception as exc:
            raise ProcessingError("Failed to inspect XLSX workbook metadata.") from exc
        finally:
            if wb is not None:
                wb.close()

        out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        return out_path, report

    def docx_to_txt(self, input_path: Path, workdir: Path, original_name: str) -> tuple[Path, dict[str, Any]]:
        out_name = build_output_filename(original_name, "txt")
        out_path = workdir / out_name
        try:
            with input_path.open("rb") as handle:
                doc = DocxDocument(handle)
                lines: list[str] = []
                for para in doc.paragraphs:
                    if para.text.strip():
                        lines.append(para.text)
                for table in doc.tables:
                    for row in table.rows:
                        cells = [cell.text.strip().replace("\n", " ") for cell in row.cells]
                        if any(cells):
                            lines.append(" | ".join(cells))
                para_count = len(doc.paragraphs)
                table_count = len(doc.tables)
        except Exception as exc:
            raise ProcessingError("Failed to extract text from DOCX document.") from exc

        content = "\n\n".join(lines).strip()
        if content:
            content += "\n"
        out_path.write_text(content, encoding="utf-8")
        return out_path, {
            "paragraph_count": para_count,
            "table_count": table_count,
            "character_count": len(content),
        }

    def pptx_to_txt(self, input_path: Path, workdir: Path, original_name: str) -> tuple[Path, dict[str, Any]]:
        out_name = build_output_filename(original_name, "txt")
        out_path = workdir / out_name
        sections: list[str] = []
        notes_count = 0

        try:
            with input_path.open("rb") as handle:
                prs = Presentation(handle)
                slide_count = len(prs.slides)
                for idx, slide in enumerate(prs.slides, start=1):
                    slide_lines: list[str] = [f"--- Slide {idx} ---"]
                    for shape in slide.shapes:
                        if shape.has_text_frame:
                            txt = "\n".join(p.text.strip() for p in shape.text_frame.paragraphs if p.text.strip())
                            if txt:
                                slide_lines.append(txt)
                        if shape.has_table:
                            for row in shape.table.rows:
                                cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                                if any(cells):
                                    slide_lines.append(" | ".join(cells))
                    if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
                        note_txt = slide.notes_slide.notes_text_frame.text.strip()
                        if note_txt:
                            notes_count += 1
                            slide_lines.append(f"[Speaker Notes]: {note_txt}")
                    sections.append("\n".join(slide_lines))
        except Exception as exc:
            raise ProcessingError("Failed to extract text from PowerPoint presentation.") from exc

        combined = "\n\n".join(sections).strip()
        if combined:
            combined += "\n"
        out_path.write_text(combined, encoding="utf-8")
        return out_path, {
            "slide_count": slide_count,
            "slides_with_notes": notes_count,
            "character_count": len(combined),
        }

    def pptx_metadata(self, input_path: Path, workdir: Path, original_name: str) -> tuple[Path, dict[str, Any]]:
        out_name = build_output_filename(original_name, "json", suffix="_metadata")
        out_path = workdir / out_name
        try:
            with input_path.open("rb") as handle:
                prs = Presentation(handle)
                props = prs.core_properties
                total_shapes = sum(len(s.shapes) for s in prs.slides)
                slides_with_notes = sum(
                    1
                    for s in prs.slides
                    if s.has_notes_slide
                    and s.notes_slide.notes_text_frame is not None
                    and bool(s.notes_slide.notes_text_frame.text.strip())
                )
                report: dict[str, Any] = {
                    "filename": original_name,
                    "slide_count": len(prs.slides),
                    "total_shape_count": total_shapes,
                    "slides_with_notes": slides_with_notes,
                    "slide_width_pt": round(float(prs.slide_width.pt), 2) if prs.slide_width else None,
                    "slide_height_pt": round(float(prs.slide_height.pt), 2) if prs.slide_height else None,
                    "core_properties": {
                        "title": (props.title or "").strip() or None,
                        "author": (props.author or "").strip() or None,
                        "subject": (props.subject or "").strip() or None,
                        "created": props.created.isoformat() if props.created else None,
                        "modified": props.modified.isoformat() if props.modified else None,
                    },
                }
        except Exception as exc:
            raise ProcessingError("Failed to inspect PowerPoint presentation metadata.") from exc

        out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        return out_path, report

    def docx_metadata(self, input_path: Path, workdir: Path, original_name: str) -> tuple[Path, dict[str, Any]]:
        out_name = build_output_filename(original_name, "json", suffix="_metadata")
        out_path = workdir / out_name
        try:
            with input_path.open("rb") as handle:
                doc = DocxDocument(handle)
                props = doc.core_properties
                word_count = sum(len(p.text.split()) for p in doc.paragraphs)
                report: dict[str, Any] = {
                    "filename": original_name,
                    "paragraph_count": len(doc.paragraphs),
                    "table_count": len(doc.tables),
                    "section_count": len(doc.sections),
                    "word_count_estimate": word_count,
                    "core_properties": {
                        "title": (props.title or "").strip() or None,
                        "author": (props.author or "").strip() or None,
                        "subject": (props.subject or "").strip() or None,
                        "created": props.created.isoformat() if props.created else None,
                        "modified": props.modified.isoformat() if props.modified else None,
                    },
                }
        except Exception as exc:
            raise ProcessingError("Failed to inspect DOCX metadata.") from exc

        out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        return out_path, report
