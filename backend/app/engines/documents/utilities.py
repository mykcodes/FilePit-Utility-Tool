"""Lightweight data, text, QR code, and safe ZIP archive utility operations."""

from __future__ import annotations

import codecs
import csv
import json
import zipfile
from pathlib import Path
from typing import Any

import segno

from app.config import Settings
from app.core.constants import ErrorCode
from app.core.exceptions import InvalidParametersError, ProcessingError
from app.core.security import validate_zip_archive_safety
from app.engines.documents.validation import validate_json_artifact, validate_zip_artifact
from app.utils.naming import build_output_filename, sanitize_display_filename


def _detect_streaming_encoding(file_path: Path) -> str:
    with file_path.open("rb") as handle:
        sample = handle.read(65536)
    is_small = len(sample) < 65536
    if sample.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if sample.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    for enc in ("utf-8", "cp1252"):
        try:
            codecs.getincrementaldecoder(enc)("strict").decode(sample, final=is_small)
            return enc
        except UnicodeDecodeError:
            continue
    raise ProcessingError("Unable to decode text file encoding cleanly.")


def _serialize_csv_value(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, (dict, list)):
        return json.dumps(val, ensure_ascii=False)
    return str(val)


class GeneralUtilityOperations:
    """Implements pure-Python JSON, CSV<->JSON, TXT cleanup, QR generation, and safe ZIP utilities."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def json_format(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        mode: str = "pretty",
        indent: int = 2,
        sort_keys: bool = False,
    ) -> tuple[Path, dict[str, Any]]:
        clean_mode = mode.lower().strip()
        if clean_mode not in {"pretty", "minify"}:
            raise InvalidParametersError("Parameter 'mode' must be 'pretty' or 'minify'.")
        if indent not in {2, 4}:
            raise InvalidParametersError("Parameter 'indent' must be 2 or 4.")

        enc = _detect_streaming_encoding(input_path)
        try:
            with input_path.open("r", encoding=enc, errors="strict") as handle:
                parsed = json.load(handle)
        except Exception as exc:
            raise InvalidParametersError("Input file does not contain valid JSON.") from exc

        suffix = "_minified" if clean_mode == "minify" else "_formatted"
        out_name = build_output_filename(original_name, "json", suffix=suffix)
        out_path = workdir / out_name

        with out_path.open("w", encoding="utf-8") as out_handle:
            if clean_mode == "minify":
                json.dump(parsed, out_handle, ensure_ascii=False, separators=(",", ":"), sort_keys=sort_keys)
            else:
                json.dump(parsed, out_handle, ensure_ascii=False, indent=indent, sort_keys=sort_keys)
                out_handle.write("\n")

        validate_json_artifact(out_path)
        return out_path, {
            "mode": clean_mode,
            "sort_keys": sort_keys,
            "original_size_bytes": input_path.stat().st_size,
            "output_size_bytes": out_path.stat().st_size,
            "top_level_type": type(parsed).__name__,
        }

    def json_to_csv(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
    ) -> tuple[Path, dict[str, Any]]:
        enc = _detect_streaming_encoding(input_path)
        try:
            with input_path.open("r", encoding=enc, errors="strict") as handle:
                parsed = json.load(handle)
        except Exception as exc:
            raise InvalidParametersError("Input file does not contain valid JSON.") from exc

        if not isinstance(parsed, list) or not parsed or not all(isinstance(item, dict) for item in parsed):
            raise InvalidParametersError(
                "JSON-to-CSV requires a non-empty JSON array of objects (e.g. [{\"col\": \"val\"}])."
            )

        headers: list[str] = []
        seen_headers: set[str] = set()
        for row in parsed:
            for key in row.keys():
                key_str = str(key)
                if key_str not in seen_headers:
                    seen_headers.add(key_str)
                    headers.append(key_str)

        out_name = build_output_filename(original_name, "csv")
        out_path = workdir / out_name
        with out_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(headers)
            for row in parsed:
                writer.writerow([_serialize_csv_value(row.get(h)) for h in headers])

        return out_path, {
            "row_count": len(parsed),
            "column_count": len(headers),
            "columns": headers[:50],
        }

    def csv_to_json(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        use_header: bool = True,
        delimiter: str = "",
    ) -> tuple[Path, dict[str, Any]]:
        enc = _detect_streaming_encoding(input_path)
        with input_path.open("r", encoding=enc, errors="strict", newline="") as probe_handle:
            sample = probe_handle.read(8192)

        chosen_delimiter = delimiter
        if chosen_delimiter == "\\t":
            chosen_delimiter = "\t"
        elif not chosen_delimiter:
            try:
                chosen_delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
            except csv.Error:
                chosen_delimiter = ","

        out_name = build_output_filename(original_name, "json")
        out_path = workdir / out_name

        row_count = 0
        col_names: list[str] = []
        try:
            with input_path.open("r", encoding=enc, errors="strict", newline="") as in_handle, out_path.open(
                "w", encoding="utf-8"
            ) as out_handle:
                reader = csv.reader(in_handle, delimiter=chosen_delimiter)
                out_handle.write("[\n")
                first_item = True

                for idx, row in enumerate(reader):
                    if idx == 0 and use_header:
                        seen_cols: dict[str, int] = {}
                        for c_idx, raw_col in enumerate(row):
                            base_col = raw_col.strip() or f"col_{c_idx + 1}"
                            count = seen_cols.get(base_col, 0) + 1
                            seen_cols[base_col] = count
                            col_names.append(base_col if count == 1 else f"{base_col}_{count}")
                        continue

                    if use_header and col_names:
                        obj = {
                            col_names[c_idx] if c_idx < len(col_names) else f"col_{c_idx + 1}": val
                            for c_idx, val in enumerate(row)
                        }
                        item_json = json.dumps(obj, ensure_ascii=False)
                    else:
                        item_json = json.dumps(row, ensure_ascii=False)

                    if not first_item:
                        out_handle.write(",\n")
                    out_handle.write("  " + item_json)
                    first_item = False
                    row_count += 1

                out_handle.write("\n]\n")
        except csv.Error as exc:
            raise InvalidParametersError("Failed to parse CSV rows into JSON.") from exc

        validate_json_artifact(out_path)
        return out_path, {
            "row_count": row_count,
            "use_header": use_header,
            "delimiter": chosen_delimiter,
            "columns": col_names[:50] if use_header else [],
        }

    def txt_cleanup(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        line_endings: str = "lf",
        strip_trailing_whitespace: bool = True,
        remove_empty_lines: bool = False,
        deduplicate_lines: bool = False,
        case_transform: str = "none",
    ) -> tuple[Path, dict[str, Any]]:
        ending_mode = line_endings.lower().strip()
        if ending_mode not in {"lf", "crlf"}:
            raise InvalidParametersError("Parameter 'line_endings' must be 'lf' or 'crlf'.")
        case_mode = case_transform.lower().strip()
        if case_mode not in {"none", "lowercase", "uppercase", "title"}:
            raise InvalidParametersError("Parameter 'case_transform' must be 'none', 'lowercase', 'uppercase', or 'title'.")

        enc = _detect_streaming_encoding(input_path)
        newline_str = "\r\n" if ending_mode == "crlf" else "\n"
        out_name = build_output_filename(original_name, "txt", suffix="_cleaned")
        out_path = workdir / out_name

        in_lines = 0
        out_lines = 0
        seen_hashes: set[int] = set()
        with input_path.open("r", encoding=enc, errors="strict") as in_handle, out_path.open(
            "w", encoding="utf-8", newline=""
        ) as out_handle:
            for raw_line in in_handle:
                in_lines += 1
                line = raw_line.rstrip("\r\n")
                if strip_trailing_whitespace:
                    line = line.rstrip(" \t")
                if remove_empty_lines and not line.strip():
                    continue
                if case_mode == "lowercase":
                    line = line.lower()
                elif case_mode == "uppercase":
                    line = line.upper()
                elif case_mode == "title":
                    line = line.title()
                if deduplicate_lines:
                    h = hash(line)
                    if h in seen_hashes:
                        continue
                    seen_hashes.add(h)
                out_handle.write(line + newline_str)
                out_lines += 1

        return out_path, {
            "input_lines": in_lines,
            "output_lines": out_lines,
            "line_endings": ending_mode,
            "case_transform": case_mode,
        }

    def txt_to_qr(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        output_format: str = "png",
        error_correction: str = "M",
        scale: int = 8,
        border: int = 4,
    ) -> tuple[Path, str, dict[str, Any]]:
        fmt = output_format.lower().strip()
        if fmt not in {"png", "svg"}:
            raise InvalidParametersError("Parameter 'output_format' must be 'png' or 'svg'.")
        err = error_correction.upper().strip()
        if err not in {"L", "M", "Q", "H"}:
            raise InvalidParametersError("Parameter 'error_correction' must be 'L', 'M', 'Q', or 'H'.")
        if scale < 2 or scale > 20:
            raise InvalidParametersError("Parameter 'scale' must be between 2 and 20.")
        if border < 1 or border > 10:
            raise InvalidParametersError("Parameter 'border' must be between 1 and 10.")

        enc = _detect_streaming_encoding(input_path)
        with input_path.open("r", encoding=enc, errors="strict") as handle:
            content = handle.read(2005).strip()
        if not content:
            raise InvalidParametersError("Text file is empty; provide 1 to 2000 characters to encode in a QR code.")
        if len(content) > 2000:
            raise InvalidParametersError("QR code content exceeds maximum safe limit of 2000 characters.")

        qr = segno.make(content, error=err)
        out_name = build_output_filename(original_name, fmt, suffix="_qr")
        out_path = workdir / out_name
        qr.save(str(out_path), kind=fmt, scale=scale, border=border)

        return out_path, fmt, {
            "output_format": fmt,
            "error_correction": err,
            "version": qr.version,
            "scale": scale,
            "border": border,
            "encoded_length": len(content),
        }

    def files_to_zip(
        self,
        *,
        primary_path: Path,
        primary_name: str,
        additional_inputs: list[tuple[Path, str, str]],
        workdir: Path,
    ) -> tuple[Path, dict[str, Any]]:
        all_files: list[tuple[Path, str]] = [(primary_path, primary_name)]
        all_files.extend((path, name) for path, name, _ in additional_inputs)

        if len(all_files) > self._settings.max_merge_files:
            raise InvalidParametersError(f"Cannot archive more than {self._settings.max_merge_files} files at once.")

        total_size = sum(p.stat().st_size for p, _ in all_files if p.is_file())
        if total_size > self._settings.max_archive_uncompressed_bytes:
            raise InvalidParametersError("Total size of selected files exceeds archive size limit.")

        out_name = build_output_filename(primary_name, "zip", suffix="_archive")
        out_path = workdir / out_name
        used_names: dict[str, int] = {}
        entry_names: list[str] = []

        with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for src_path, disp_name in all_files:
                safe_name = sanitize_display_filename(disp_name, fallback="file.bin")
                count = used_names.get(safe_name.lower(), 0) + 1
                used_names[safe_name.lower()] = count
                if count > 1:
                    stem, dot, ext = safe_name.rpartition(".")
                    arc_name = f"{stem} ({count}).{ext}" if dot else f"{safe_name} ({count})"
                else:
                    arc_name = safe_name
                zf.write(src_path, arcname=arc_name)
                entry_names.append(arc_name)

        validate_zip_artifact(out_path)
        return out_path, {
            "file_count": len(entry_names),
            "entries": entry_names,
            "uncompressed_bytes": total_size,
            "compressed_bytes": out_path.stat().st_size,
        }

    def zip_inspect(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
    ) -> tuple[Path, dict[str, Any]]:
        infos = validate_zip_archive_safety(
            input_path,
            max_entries=self._settings.max_archive_entries,
            max_uncompressed_bytes=self._settings.max_archive_uncompressed_bytes,
            max_compression_ratio=self._settings.max_compression_ratio,
            allow_encrypted=True,
        )
        entries = [
            {
                "filename": info.filename,
                "uncompressed_bytes": info.file_size,
                "compressed_bytes": info.compress_size,
                "is_dir": info.is_dir(),
                "encrypted": bool(info.flag_bits & 0x1),
            }
            for info in infos
        ]
        report = {
            "filename": original_name,
            "archive_size_bytes": input_path.stat().st_size,
            "entry_count": len(entries),
            "total_uncompressed_bytes": sum(item["uncompressed_bytes"] for item in entries),
            "total_compressed_bytes": sum(item["compressed_bytes"] for item in entries),
            "entries": entries,
        }
        out_name = build_output_filename(original_name, "json", suffix="_contents")
        out_path = workdir / out_name
        out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        validate_json_artifact(out_path)
        return out_path, {
            "entry_count": report["entry_count"],
            "total_uncompressed_bytes": report["total_uncompressed_bytes"],
            "total_compressed_bytes": report["total_compressed_bytes"],
        }
