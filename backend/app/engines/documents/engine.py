"""Document Processing Engine coordinating Office-to-PDF, PDF, Spreadsheet, Word, and TXT operations."""

from __future__ import annotations

from typing import Any

from app.config import Settings
from app.core.constants import (
    FileCategory,
    MIME_CSV,
    MIME_DOCX,
    MIME_HTML,
    MIME_JPEG,
    MIME_PDF,
    MIME_PNG,
    MIME_SVG,
    MIME_TXT,
    MIME_XLSX,
    MIME_ZIP,
)
from app.core.exceptions import InvalidParametersError, UnsupportedConversionError
from app.engines.base import (
    BaseProcessingEngine,
    DependencyStatusInfo,
    EngineExecutionInput,
    EngineExecutionOutput,
    OperationSpec,
    ParameterDefinition,
)
from app.engines.documents.libreoffice import LibreOfficeConverter
from app.engines.documents.office import OfficeDocumentOperations
from app.engines.documents.pdf import (
    PdfOperations,
    expand_ranges_to_page_indices,
    parse_page_ranges,
    parse_page_reorder_sequence,
)
from app.engines.documents.utilities import GeneralUtilityOperations
from app.engines.documents.validation import validate_output_artifact
from app.utils.naming import build_output_filename

_OUTPUT_MIME_BY_FORMAT: dict[str, str] = {
    "pdf": MIME_PDF,
    "docx": MIME_DOCX,
    "txt": MIME_TXT,
    "html": MIME_HTML,
    "svg": MIME_SVG,
    "png": MIME_PNG,
    "jpg": MIME_JPEG,
    "csv": MIME_CSV,
    "xlsx": MIME_XLSX,
    "zip": MIME_ZIP,
    "json": "application/json",
}

_ARCHIVE_PACKABLE_FORMATS: tuple[str, ...] = (
    "pdf",
    "docx",
    "pptx",
    "xlsx",
    "csv",
    "txt",
    "html",
    "json",
    "jpg",
    "png",
    "webp",
    "heic",
    "tiff",
    "mp4",
    "mov",
    "mkv",
    "webm",
    "mp3",
    "wav",
    "aac",
)


class DocumentProcessingEngine(BaseProcessingEngine):
    """Production document processing engine for PDF, DOCX, PPTX, XLSX, CSV, and TXT workflows."""

    name = "document"
    category = FileCategory.DOCUMENT

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._libreoffice = LibreOfficeConverter(settings)
        self._pdf_ops = PdfOperations(
            max_pages_render=settings.max_pdf_pages_render,
            max_merge_files=settings.max_merge_files,
        )
        self._office_ops = OfficeDocumentOperations()
        self._util_ops = GeneralUtilityOperations(settings)

        self._specs: list[OperationSpec] = [
            # Office to PDF (LibreOffice headless)
            OperationSpec(
                operation="docx_to_pdf",
                label="Convert DOCX to PDF",
                description="Convert a Word document (.docx) into a PDF using headless LibreOffice.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("docx",),
                output_format="pdf",
                required_dependencies=("libreoffice",),
                resource_tier="heavy",
            ),
            OperationSpec(
                operation="pptx_to_pdf",
                label="Convert PPTX to PDF",
                description="Convert a PowerPoint presentation (.pptx) into a PDF using headless LibreOffice.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("pptx",),
                output_format="pdf",
                required_dependencies=("libreoffice",),
                resource_tier="heavy",
            ),
            OperationSpec(
                operation="xlsx_to_pdf",
                label="Convert XLSX to PDF",
                description="Convert an Excel workbook (.xlsx) into a PDF using headless LibreOffice.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("xlsx",),
                output_format="pdf",
                required_dependencies=("libreoffice",),
                resource_tier="heavy",
            ),
            # Text to PDF
            OperationSpec(
                operation="txt_to_pdf",
                label="Convert TXT to PDF",
                description="Render a UTF-8/CP1252 plain-text (.txt) file into a paginated PDF document.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("txt",),
                output_format="pdf",
                required_dependencies=("pymupdf",),
                resource_tier="light",
                parameters=(
                    ParameterDefinition(
                        name="page_size",
                        type="string",
                        required=False,
                        default="a4",
                        description="Target page size ('a4' or 'letter').",
                        options=("a4", "letter"),
                    ),
                    ParameterDefinition(
                        name="font_size",
                        type="integer",
                        required=False,
                        default=11,
                        description="Body font size in points (8 to 24).",
                    ),
                    ParameterDefinition(
                        name="monospace",
                        type="boolean",
                        required=False,
                        default=False,
                        description="Render text with a monospace font instead of sans-serif.",
                    ),
                ),
                caveats=(
                    "Plain-text conversion wraps lines using default document fonts; rich styling and rare "
                    "non-system Unicode glyphs outside bundled font coverage may vary."
                ),
            ),
            # PDF operations
            OperationSpec(
                operation="pdf_to_docx",
                label="Convert PDF to DOCX",
                description="Convert a PDF document into an editable Word (.docx) file.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("pdf",),
                output_format="docx",
                required_dependencies=("pymupdf", "pdf2docx", "python-docx"),
                resource_tier="heavy",
                caveats=(
                    "PDF-to-DOCX layout reconstruction is inherently approximate; "
                    "complex tables, multi-column layouts, or scanned PDFs may require manual adjustment."
                ),
            ),
            OperationSpec(
                operation="pdf_to_txt",
                label="Extract Text from PDF",
                description="Extract readable text per page from a PDF into a UTF-8 .txt file.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("pdf",),
                output_format="txt",
                required_dependencies=("pymupdf",),
                resource_tier="light",
            ),
            OperationSpec(
                operation="pdf_to_png",
                label="Render PDF to PNG",
                description="Render PDF pages as PNG image(s). Multiple pages are packaged as a ZIP archive.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("pdf",),
                output_format="png",
                required_dependencies=("pymupdf", "pillow"),
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(
                        name="dpi",
                        type="integer",
                        required=False,
                        default=150,
                        description="Render resolution in DPI (72 to 300).",
                    ),
                    ParameterDefinition(
                        name="page_ranges",
                        type="string",
                        required=False,
                        default="",
                        description="Optional 1-based page selection (e.g. '1-3, 5'). Blank renders all pages.",
                    ),
                ),
            ),
            OperationSpec(
                operation="pdf_to_jpg",
                label="Render PDF to JPG",
                description="Render PDF pages as JPEG image(s). Multiple pages are packaged as a ZIP archive.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("pdf",),
                output_format="jpg",
                required_dependencies=("pymupdf", "pillow"),
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(
                        name="dpi",
                        type="integer",
                        required=False,
                        default=150,
                        description="Render resolution in DPI (72 to 300).",
                    ),
                    ParameterDefinition(
                        name="page_ranges",
                        type="string",
                        required=False,
                        default="",
                        description="Optional 1-based page selection (e.g. '1-3, 5'). Blank renders all pages.",
                    ),
                ),
            ),
            OperationSpec(
                operation="pdf_merge",
                label="Merge PDFs",
                description="Combine two or more uploaded PDF documents while preserving exact page order.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("pdf",),
                output_format="pdf",
                required_dependencies=("pypdf", "pymupdf"),
                resource_tier="standard",
                supports_multiple_inputs=True,
                min_inputs=2,
                max_inputs=self._settings.max_merge_files,
                parameters=(),
            ),
            OperationSpec(
                operation="pdf_split",
                label="Split PDF by Page Ranges",
                description="Extract specified page ranges (e.g. '1-2, 3-5') into individual PDFs (ZIP if multiple ranges).",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("pdf",),
                output_format="pdf",
                required_dependencies=("pypdf", "pymupdf"),
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(
                        name="page_ranges",
                        type="string",
                        required=True,
                        default="1-1",
                        description="Comma-separated 1-based page ranges (e.g. '1-2, 3-5').",
                    ),
                ),
            ),
            OperationSpec(
                operation="pdf_extract_pages",
                label="Extract PDF Pages",
                description="Extract selected pages or ranges (e.g. '1, 3-5') into a single new PDF document.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("pdf",),
                output_format="pdf",
                required_dependencies=("pypdf", "pymupdf"),
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(
                        name="page_ranges",
                        type="string",
                        required=True,
                        default="1",
                        description="Comma-separated 1-based page numbers or ranges (e.g. '1, 3-5').",
                    ),
                ),
            ),
            OperationSpec(
                operation="pdf_rotate",
                label="Rotate PDF Pages",
                description="Rotate all or selected PDF pages clockwise by 90, 180, or 270 degrees.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("pdf",),
                output_format="pdf",
                required_dependencies=("pymupdf",),
                resource_tier="light",
                parameters=(
                    ParameterDefinition(
                        name="angle",
                        type="integer",
                        required=True,
                        default=90,
                        description="Clockwise rotation angle in degrees (90, 180, or 270).",
                        options=(90, 180, 270),
                    ),
                    ParameterDefinition(
                        name="page_ranges",
                        type="string",
                        required=False,
                        default="",
                        description="Optional 1-based pages to rotate (e.g. '1-2, 4'). Blank rotates all pages.",
                    ),
                ),
            ),
            OperationSpec(
                operation="pdf_compress",
                label="Compress PDF",
                description="Optimize and compress a PDF using configurable 'low', 'medium', or 'high' compression profiles.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("pdf",),
                output_format="pdf",
                required_dependencies=("pymupdf",),
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(
                        name="profile",
                        type="string",
                        required=False,
                        default="medium",
                        description="Compression profile: 'low' (lossless cleanup), 'medium' (balanced), or 'high' (smaller images).",
                        options=("low", "medium", "high"),
                    ),
                ),
                caveats=(
                    "'low' avoids raster image re-encoding; 'medium' and 'high' apply lossy image downsampling "
                    "and JPEG recompression. Text-only or already-optimized PDFs may see minimal reduction."
                ),
            ),
            OperationSpec(
                operation="pdf_encrypt",
                label="Protect PDF with Password",
                description="Encrypt a PDF document with AES password protection.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("pdf",),
                output_format="pdf",
                required_dependencies=("pymupdf",),
                resource_tier="light",
                parameters=(
                    ParameterDefinition(
                        name="user_password",
                        type="string",
                        required=True,
                        default="",
                        description="Password required to open the protected PDF.",
                    ),
                    ParameterDefinition(
                        name="owner_password",
                        type="string",
                        required=False,
                        default="",
                        description="Optional permissions owner password (defaults to user_password).",
                    ),
                    ParameterDefinition(
                        name="encryption_level",
                        type="string",
                        required=False,
                        default="aes256",
                        description="AES cipher strength ('aes256' or 'aes128').",
                        options=("aes256", "aes128"),
                    ),
                ),
            ),
            OperationSpec(
                operation="pdf_decrypt",
                label="Decrypt Password-Protected PDF",
                description="Remove password encryption from a protected PDF using the user-supplied password.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("pdf",),
                output_format="pdf",
                required_dependencies=("pymupdf",),
                resource_tier="light",
                parameters=(
                    ParameterDefinition(
                        name="password",
                        type="string",
                        required=True,
                        default="",
                        description="Password required to unlock the encrypted PDF.",
                    ),
                ),
            ),
            OperationSpec(
                operation="pdf_metadata",
                label="Inspect PDF Metadata",
                description="Inspect page count, page dimensions, encryption status, bookmarks, and document info.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("pdf",),
                output_format="json",
                required_dependencies=("pymupdf",),
                resource_tier="light",
            ),
            OperationSpec(
                operation="pdf_page_numbers",
                label="Add PDF Page Numbers",
                description="Stamp formatted page numbers in headers or footers across all or selected PDF pages.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("pdf",),
                output_format="pdf",
                required_dependencies=("pymupdf",),
                resource_tier="light",
                parameters=(
                    ParameterDefinition(
                        name="position",
                        type="string",
                        required=False,
                        default="bottom_center",
                        description="Placement of page numbers.",
                        options=("bottom_center", "bottom_right", "bottom_left", "top_center", "top_right", "top_left"),
                    ),
                    ParameterDefinition(
                        name="number_format",
                        type="string",
                        required=False,
                        default="n_of_total",
                        description="Number label format ('number', 'n_of_total', or 'page_n_of_total').",
                        options=("number", "n_of_total", "page_n_of_total"),
                    ),
                    ParameterDefinition(
                        name="start_number",
                        type="integer",
                        required=False,
                        default=1,
                        description="Starting number for page 1 (>= 1).",
                    ),
                    ParameterDefinition(
                        name="font_size",
                        type="integer",
                        required=False,
                        default=10,
                        description="Font size in points (6 to 36).",
                    ),
                    ParameterDefinition(
                        name="page_ranges",
                        type="string",
                        required=False,
                        default="",
                        description="Optional 1-based pages to stamp (blank stamps all pages).",
                    ),
                ),
            ),
            OperationSpec(
                operation="pdf_watermark",
                label="Watermark PDF",
                description="Overlay a translucent diagonal, centered, header, or footer text watermark onto PDF pages.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("pdf",),
                output_format="pdf",
                required_dependencies=("pymupdf",),
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(
                        name="text",
                        type="string",
                        required=True,
                        default="CONFIDENTIAL",
                        description="Watermark text (1 to 120 characters).",
                    ),
                    ParameterDefinition(
                        name="position",
                        type="string",
                        required=False,
                        default="diagonal",
                        description="Placement ('diagonal', 'center', 'header', or 'footer').",
                        options=("diagonal", "center", "header", "footer"),
                    ),
                    ParameterDefinition(
                        name="opacity",
                        type="number",
                        required=False,
                        default=0.25,
                        description="Watermark opacity (0.05 to 1.0).",
                    ),
                    ParameterDefinition(
                        name="font_size",
                        type="integer",
                        required=False,
                        default=42,
                        description="Font size in points (10 to 96).",
                    ),
                    ParameterDefinition(
                        name="page_ranges",
                        type="string",
                        required=False,
                        default="",
                        description="Optional 1-based pages to watermark (blank applies to all pages).",
                    ),
                ),
            ),
            OperationSpec(
                operation="pdf_reorder_pages",
                label="Reorder PDF Pages",
                description="Rearrange or reverse PDF pages using explicit ordered page expressions (e.g. '3, 1-2' or '5-1').",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("pdf",),
                output_format="pdf",
                required_dependencies=("pypdf", "pymupdf"),
                resource_tier="light",
                parameters=(
                    ParameterDefinition(
                        name="page_order",
                        type="string",
                        required=True,
                        default="1",
                        description="Ordered 1-based page list or ranges including reverse order (e.g. '3, 1-2' or '5-1').",
                    ),
                ),
            ),
            OperationSpec(
                operation="pdf_extract_images",
                label="Extract Embedded Images from PDF",
                description="Extract embedded raster images from a PDF document (packaged as a ZIP archive if multiple).",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("pdf",),
                output_format="zip",
                required_dependencies=("pymupdf", "pillow"),
                resource_tier="standard",
            ),
            OperationSpec(
                operation="pdf_to_html",
                label="Convert PDF to HTML",
                description="Export PDF page content as a standalone responsive UTF-8 HTML document.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("pdf",),
                output_format="html",
                required_dependencies=("pymupdf",),
                resource_tier="light",
                caveats="Text/positioned layout export via PyMuPDF; complex magazine graphics may simplify.",
            ),
            OperationSpec(
                operation="html_to_pdf",
                label="Convert HTML to PDF",
                description="Sanitize static HTML files (stripping scripts and external network/file links) and render to PDF.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("html",),
                output_format="pdf",
                required_dependencies=("pymupdf",),
                resource_tier="light",
                parameters=(
                    ParameterDefinition(
                        name="page_size",
                        type="string",
                        required=False,
                        default="a4",
                        description="Target PDF page size ('a4' or 'letter').",
                        options=("a4", "letter"),
                    ),
                ),
                caveats="Static HTML/CSS rendering via PyMuPDF Story; external http/https/file references and JavaScript are stripped for security.",
            ),
            # Spreadsheet operations
            OperationSpec(
                operation="xlsx_to_csv",
                label="Convert XLSX to CSV",
                description="Export worksheets to CSV. Multi-sheet workbooks export as a ZIP unless sheet_name is specified.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("xlsx",),
                output_format="csv",
                required_dependencies=("openpyxl",),
                resource_tier="light",
                parameters=(
                    ParameterDefinition(
                        name="sheet_name",
                        type="string",
                        required=False,
                        default="",
                        description="Optional exact worksheet name to export as a single CSV.",
                    ),
                ),
            ),
            OperationSpec(
                operation="csv_to_xlsx",
                label="Convert CSV to XLSX",
                description="Convert a CSV dataset into an Excel (.xlsx) workbook preserving worksheet naming.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("csv",),
                output_format="xlsx",
                required_dependencies=("openpyxl",),
                resource_tier="light",
                parameters=(
                    ParameterDefinition(
                        name="sheet_name",
                        type="string",
                        required=False,
                        default="Sheet1",
                        description="Target worksheet name (max 31 characters).",
                    ),
                    ParameterDefinition(
                        name="delimiter",
                        type="string",
                        required=False,
                        default="",
                        description="Optional delimiter override (',', ';', '\\t', '|'). Blank auto-detects.",
                        options=("", ",", ";", "\\t", "|"),
                    ),
                ),
            ),
            OperationSpec(
                operation="xlsx_metadata",
                label="Inspect XLSX Metadata & Worksheets",
                description="List all worksheets, row/column dimensions, and Excel workbook properties.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("xlsx",),
                output_format="json",
                required_dependencies=("openpyxl",),
                resource_tier="light",
            ),
            # Word operations
            OperationSpec(
                operation="docx_to_txt",
                label="Extract Text from DOCX",
                description="Extract paragraphs and table contents from a Word (.docx) document into UTF-8 .txt.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("docx",),
                output_format="txt",
                required_dependencies=("python-docx",),
                resource_tier="light",
            ),
            OperationSpec(
                operation="docx_metadata",
                label="Inspect DOCX Metadata",
                description="Inspect Word core properties, paragraph/table/section counts, and word count estimate.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("docx",),
                output_format="json",
                required_dependencies=("python-docx",),
                resource_tier="light",
            ),
            # PowerPoint operations
            OperationSpec(
                operation="pptx_to_txt",
                label="Extract Text from PPTX",
                description="Extract slide titles, body text, table rows, and speaker notes from PowerPoint (.pptx) into UTF-8 .txt.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("pptx",),
                output_format="txt",
                required_dependencies=("python-pptx",),
                resource_tier="light",
            ),
            OperationSpec(
                operation="pptx_metadata",
                label="Inspect PPTX Metadata",
                description="Inspect PowerPoint slide count, shape/notes counts, slide size, and core properties.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("pptx",),
                output_format="json",
                required_dependencies=("python-pptx",),
                resource_tier="light",
            ),
            # Data, Text, QR, & Archive utilities
            OperationSpec(
                operation="json_format",
                label="Format / Minify JSON",
                description="Validate and format (2/4-space indent, optional sorted keys) or minify JSON files.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("json",),
                output_format="json",
                required_dependencies=(),
                resource_tier="light",
                parameters=(
                    ParameterDefinition(
                        name="mode",
                        type="string",
                        required=False,
                        default="pretty",
                        description="Formatting mode ('pretty' or 'minify').",
                        options=("pretty", "minify"),
                    ),
                    ParameterDefinition(
                        name="indent",
                        type="integer",
                        required=False,
                        default=2,
                        description="Indentation spaces in 'pretty' mode (2 or 4).",
                        options=(2, 4),
                    ),
                    ParameterDefinition(
                        name="sort_keys",
                        type="boolean",
                        required=False,
                        default=False,
                        description="Sort JSON object keys alphabetically.",
                    ),
                ),
            ),
            OperationSpec(
                operation="json_to_csv",
                label="Convert JSON Array to CSV",
                description="Convert a JSON array of objects ([{...}]) into a UTF-8 CSV table.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("json",),
                output_format="csv",
                required_dependencies=(),
                resource_tier="light",
            ),
            OperationSpec(
                operation="csv_to_json",
                label="Convert CSV to JSON",
                description="Stream CSV rows into a structured UTF-8 JSON array.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("csv",),
                output_format="json",
                required_dependencies=(),
                resource_tier="light",
                parameters=(
                    ParameterDefinition(
                        name="use_header",
                        type="boolean",
                        required=False,
                        default=True,
                        description="Treat first CSV row as JSON object keys (false outputs array of arrays).",
                    ),
                    ParameterDefinition(
                        name="delimiter",
                        type="string",
                        required=False,
                        default="",
                        description="Optional delimiter override (',', ';', '\\t', '|'). Blank auto-detects.",
                        options=("", ",", ";", "\\t", "|"),
                    ),
                ),
            ),
            OperationSpec(
                operation="txt_cleanup",
                label="Clean & Normalize Text",
                description="Normalize line endings, strip trailing spaces, optionally remove empty/duplicate lines and transform case.",
                engine=self.name,
                category=FileCategory.DOCUMENT,
                input_formats=("txt",),
                output_format="txt",
                required_dependencies=(),
                resource_tier="light",
                parameters=(
                    ParameterDefinition(
                        name="line_endings",
                        type="string",
                        required=False,
                        default="lf",
                        description="Target line endings ('lf' or 'crlf').",
                        options=("lf", "crlf"),
                    ),
                    ParameterDefinition(
                        name="strip_trailing_whitespace",
                        type="boolean",
                        required=False,
                        default=True,
                        description="Remove trailing spaces and tabs on each line.",
                    ),
                    ParameterDefinition(
                        name="remove_empty_lines",
                        type="boolean",
                        required=False,
                        default=False,
                        description="Omit blank lines from output.",
                    ),
                    ParameterDefinition(
                        name="deduplicate_lines",
                        type="boolean",
                        required=False,
                        default=False,
                        description="Keep only the first occurrence of duplicate lines.",
                    ),
                    ParameterDefinition(
                        name="case_transform",
                        type="string",
                        required=False,
                        default="none",
                        description="Case adjustment ('none', 'lowercase', 'uppercase', or 'title').",
                        options=("none", "lowercase", "uppercase", "title"),
                    ),
                ),
            ),
            OperationSpec(
                operation="txt_to_qr",
                label="Generate QR Code from Text",
                description="Encode text or URL from a .txt file (up to 2,000 characters) into a PNG or SVG QR code.",
                engine=self.name,
                category=FileCategory.IMAGE,
                input_formats=("txt",),
                output_format="png",
                required_dependencies=("segno",),
                resource_tier="light",
                parameters=(
                    ParameterDefinition(
                        name="output_format",
                        type="string",
                        required=False,
                        default="png",
                        description="Output image format ('png' or 'svg').",
                        options=("png", "svg"),
                    ),
                    ParameterDefinition(
                        name="error_correction",
                        type="string",
                        required=False,
                        default="M",
                        description="QR error correction level ('L', 'M', 'Q', or 'H').",
                        options=("L", "M", "Q", "H"),
                    ),
                    ParameterDefinition(
                        name="scale",
                        type="integer",
                        required=False,
                        default=8,
                        description="Module pixel scale factor (2 to 20).",
                    ),
                    ParameterDefinition(
                        name="border",
                        type="integer",
                        required=False,
                        default=4,
                        description="Quiet-zone border width in modules (1 to 10).",
                    ),
                ),
            ),
            OperationSpec(
                operation="files_to_zip",
                label="Create ZIP Archive",
                description="Compress the selected file and any additional session files into a single ZIP archive.",
                engine=self.name,
                category=FileCategory.ARCHIVE,
                input_formats=_ARCHIVE_PACKABLE_FORMATS,
                output_format="zip",
                required_dependencies=(),
                resource_tier="light",
                supports_multiple_inputs=True,
                min_inputs=1,
                max_inputs=self._settings.max_merge_files,
            ),
            OperationSpec(
                operation="zip_inspect",
                label="Inspect ZIP Archive Contents",
                description="List ZIP archive entries, compressed/uncompressed sizes, and encryption flags safely.",
                engine=self.name,
                category=FileCategory.ARCHIVE,
                input_formats=("zip",),
                output_format="json",
                required_dependencies=(),
                resource_tier="light",
            ),
        ]

    def list_operations(self) -> list[OperationSpec]:
        return list(self._specs)

    def check_dependencies(self) -> dict[str, DependencyStatusInfo]:
        lo_available, lo_detail = self._libreoffice.is_available()
        return {
            "libreoffice": DependencyStatusInfo(
                name="libreoffice",
                available=lo_available,
                required_for=["docx_to_pdf", "pptx_to_pdf", "xlsx_to_pdf"],
                details=lo_detail,
                executable_found=lo_available,
            ),
            "pymupdf": DependencyStatusInfo(
                name="pymupdf",
                available=True,
                required_for=[
                    "txt_to_pdf",
                    "pdf_to_docx",
                    "pdf_to_txt",
                    "pdf_to_png",
                    "pdf_to_jpg",
                    "pdf_merge",
                    "pdf_split",
                    "pdf_extract_pages",
                    "pdf_rotate",
                    "pdf_compress",
                    "pdf_encrypt",
                    "pdf_decrypt",
                    "pdf_metadata",
                    "pdf_page_numbers",
                    "pdf_watermark",
                    "pdf_reorder_pages",
                    "pdf_extract_images",
                    "pdf_to_html",
                    "html_to_pdf",
                ],
                details="PyMuPDF library available.",
            ),
            "pypdf": DependencyStatusInfo(
                name="pypdf",
                available=True,
                required_for=["pdf_merge", "pdf_split", "pdf_extract_pages", "pdf_reorder_pages"],
                details="pypdf library available.",
            ),
            "pdf2docx": DependencyStatusInfo(
                name="pdf2docx",
                available=True,
                required_for=["pdf_to_docx"],
                details="pdf2docx library available (layout reconstruction is best-effort).",
            ),
            "python-docx": DependencyStatusInfo(
                name="python-docx",
                available=True,
                required_for=["docx_to_txt", "docx_metadata", "pdf_to_docx"],
                details="python-docx library available.",
            ),
            "python-pptx": DependencyStatusInfo(
                name="python-pptx",
                available=True,
                required_for=["pptx_to_txt", "pptx_metadata"],
                details="python-pptx library available.",
            ),
            "openpyxl": DependencyStatusInfo(
                name="openpyxl",
                available=True,
                required_for=["xlsx_to_csv", "csv_to_xlsx", "xlsx_metadata"],
                details="openpyxl library available.",
            ),
            "pillow": DependencyStatusInfo(
                name="pillow",
                available=True,
                required_for=["pdf_to_png", "pdf_to_jpg", "pdf_extract_images"],
                details="Pillow library available.",
            ),
            "segno": DependencyStatusInfo(
                name="segno",
                available=True,
                required_for=["txt_to_qr"],
                details="segno pure-Python QR code library available.",
            ),
        }

    def validate_parameters(
        self,
        operation: str,
        parameters: dict[str, Any],
        input_metadata: dict[str, Any] | None = None,
        additional_input_count: int = 0,
    ) -> dict[str, Any]:
        params = dict(parameters or {})
        meta = input_metadata or {}
        known_pages = meta.get("page_count") if isinstance(meta.get("page_count"), int) else None

        if operation == "txt_to_pdf":
            page_size = str(params.get("page_size") or "a4").lower().strip()
            if page_size not in {"a4", "letter"}:
                raise InvalidParametersError("Parameter 'page_size' must be 'a4' or 'letter'.")
            font_size = self._parse_int(params.get("font_size", 11), "font_size")
            if font_size < 8 or font_size > 24:
                raise InvalidParametersError("Parameter 'font_size' must be between 8 and 24.")
            monospace = self._parse_bool(params.get("monospace"), False)
            return {"page_size": page_size, "font_size": font_size, "monospace": monospace}

        if operation in {"pdf_to_png", "pdf_to_jpg"}:
            dpi = self._parse_int(params.get("dpi", 150), "dpi")
            if dpi < 72 or dpi > 300:
                raise InvalidParametersError("Parameter 'dpi' must be between 72 and 300.")
            raw_ranges = str(params.get("page_ranges") or "").strip()
            if known_pages is not None:
                if raw_ranges:
                    parsed = parse_page_ranges(raw_ranges, known_pages)
                    target_count = len(expand_ranges_to_page_indices(parsed))
                else:
                    target_count = known_pages
                if target_count > self._settings.max_pdf_pages_render:
                    raise InvalidParametersError(
                        f"Requested {target_count} pages exceeds maximum render limit of {self._settings.max_pdf_pages_render}.",
                        details={
                            "requested_pages": target_count,
                            "max_pdf_pages_render": self._settings.max_pdf_pages_render,
                        },
                    )
            return {"dpi": dpi, "page_ranges": raw_ranges}

        if operation in {"pdf_split", "pdf_extract_pages"}:
            raw_ranges = str(params.get("page_ranges") or "").strip()
            if not raw_ranges:
                raise InvalidParametersError(f"Parameter 'page_ranges' is required for {operation}.")
            if known_pages is not None:
                parse_page_ranges(raw_ranges, known_pages)
            return {"page_ranges": raw_ranges}

        if operation == "pdf_rotate":
            raw_angle = params.get("angle")
            if raw_angle is None or raw_angle == "":
                raise InvalidParametersError("Parameter 'angle' is required for pdf_rotate.")
            angle = self._parse_int(raw_angle, "angle")
            if angle not in {90, 180, 270}:
                raise InvalidParametersError("Parameter 'angle' must be 90, 180, or 270.")
            raw_ranges = str(params.get("page_ranges") or "").strip()
            if raw_ranges and known_pages is not None:
                parse_page_ranges(raw_ranges, known_pages)
            return {"angle": angle, "page_ranges": raw_ranges}

        if operation == "pdf_compress":
            profile = str(params.get("profile") or "medium").lower().strip()
            if profile not in {"low", "medium", "high"}:
                raise InvalidParametersError("Parameter 'profile' must be 'low', 'medium', or 'high'.")
            return {"profile": profile}

        if operation == "pdf_encrypt":
            user_pw = str(params.get("user_password") or "")
            if not user_pw or len(user_pw) > 128:
                raise InvalidParametersError("Parameter 'user_password' is required (1 to 128 characters).")
            owner_pw = str(params.get("owner_password") or "")
            if len(owner_pw) > 128:
                raise InvalidParametersError("Parameter 'owner_password' must not exceed 128 characters.")
            level = str(params.get("encryption_level") or "aes256").lower().strip()
            if level not in {"aes256", "aes128"}:
                raise InvalidParametersError("Parameter 'encryption_level' must be 'aes256' or 'aes128'.")
            return {
                "user_password": user_pw,
                "owner_password": owner_pw or user_pw,
                "encryption_level": level,
            }

        if operation == "pdf_decrypt":
            password = str(params.get("password") or "")
            if not password or len(password) > 128:
                raise InvalidParametersError("Parameter 'password' is required (1 to 128 characters).")
            return {"password": password}

        if operation == "pdf_merge":
            total_files = 1 + additional_input_count
            if total_files < 2:
                raise InvalidParametersError(
                    "Operation 'pdf_merge' requires at least 1 file in 'additional_file_ids'."
                )
            if total_files > self._settings.max_merge_files:
                raise InvalidParametersError(
                    f"Cannot merge more than {self._settings.max_merge_files} PDFs at once."
                )
            return {}

        if operation == "xlsx_to_csv":
            sheet_name = str(params.get("sheet_name") or "").strip()
            available_sheets = meta.get("sheet_names")
            if sheet_name and isinstance(available_sheets, list) and sheet_name not in available_sheets:
                raise InvalidParametersError(
                    f"Worksheet '{sheet_name}' was not found in this workbook.",
                    details={"available_sheets": available_sheets},
                )
            return {"sheet_name": sheet_name}

        if operation == "csv_to_xlsx":
            sheet_name = str(params.get("sheet_name") or "Sheet1").strip() or "Sheet1"
            delimiter = str(params.get("delimiter") or "")
            if delimiter not in {"", ",", ";", "\t", "\\t", "|"}:
                raise InvalidParametersError("Parameter 'delimiter' must be one of ',', ';', '\\t', '|', or empty.")
            return {"sheet_name": sheet_name, "delimiter": delimiter}

        if operation == "pdf_page_numbers":
            pos = str(params.get("position") or "bottom_center").lower().strip()
            if pos not in {"bottom_center", "bottom_right", "bottom_left", "top_center", "top_right", "top_left"}:
                raise InvalidParametersError("Invalid 'position' for PDF page numbers.")
            fmt = str(params.get("number_format") or "n_of_total").lower().strip()
            if fmt not in {"number", "n_of_total", "page_n_of_total"}:
                raise InvalidParametersError("Parameter 'number_format' must be 'number', 'n_of_total', or 'page_n_of_total'.")
            start_number = self._parse_int(params.get("start_number", 1), "start_number")
            font_size = self._parse_int(params.get("font_size", 10), "font_size")
            if start_number < 1:
                raise InvalidParametersError("Parameter 'start_number' must be >= 1.")
            if font_size < 6 or font_size > 36:
                raise InvalidParametersError("Parameter 'font_size' must be between 6 and 36.")
            raw_ranges = str(params.get("page_ranges") or "").strip()
            if raw_ranges and known_pages is not None:
                parse_page_ranges(raw_ranges, known_pages)
            return {
                "position": pos,
                "number_format": fmt,
                "start_number": start_number,
                "font_size": font_size,
                "page_ranges": raw_ranges,
            }

        if operation == "pdf_watermark":
            text = str(params.get("text") or "").strip()
            if not text or len(text) > 120:
                raise InvalidParametersError("Watermark 'text' must be between 1 and 120 characters.")
            pos = str(params.get("position") or "diagonal").lower().strip()
            if pos not in {"diagonal", "center", "header", "footer"}:
                raise InvalidParametersError("Parameter 'position' must be 'diagonal', 'center', 'header', or 'footer'.")
            opacity = self._parse_float(params.get("opacity", 0.25), "opacity")
            font_size = self._parse_int(params.get("font_size", 42), "font_size")
            if opacity < 0.05 or opacity > 1.0:
                raise InvalidParametersError("Parameter 'opacity' must be between 0.05 and 1.0.")
            if font_size < 10 or font_size > 96:
                raise InvalidParametersError("Parameter 'font_size' must be between 10 and 96.")
            raw_ranges = str(params.get("page_ranges") or "").strip()
            if raw_ranges and known_pages is not None:
                parse_page_ranges(raw_ranges, known_pages)
            return {
                "text": text,
                "position": pos,
                "opacity": opacity,
                "font_size": font_size,
                "page_ranges": raw_ranges,
            }

        if operation == "pdf_reorder_pages":
            raw_order = str(params.get("page_order") or "").strip()
            if not raw_order:
                raise InvalidParametersError("Parameter 'page_order' is required.")
            if known_pages is not None:
                parse_page_reorder_sequence(raw_order, known_pages)
            return {"page_order": raw_order}

        if operation == "html_to_pdf":
            page_size = str(params.get("page_size") or "a4").lower().strip()
            if page_size not in {"a4", "letter"}:
                raise InvalidParametersError("Parameter 'page_size' must be 'a4' or 'letter'.")
            return {"page_size": page_size}

        if operation == "json_format":
            mode = str(params.get("mode") or "pretty").lower().strip()
            if mode not in {"pretty", "minify"}:
                raise InvalidParametersError("Parameter 'mode' must be 'pretty' or 'minify'.")
            indent = self._parse_int(params.get("indent", 2), "indent")
            if indent not in {2, 4}:
                raise InvalidParametersError("Parameter 'indent' must be 2 or 4.")
            sort_keys = self._parse_bool(params.get("sort_keys"), False)
            return {"mode": mode, "indent": indent, "sort_keys": sort_keys}

        if operation == "csv_to_json":
            use_header = self._parse_bool(params.get("use_header"), True)
            delimiter = str(params.get("delimiter") or "")
            if delimiter not in {"", ",", ";", "\t", "\\t", "|"}:
                raise InvalidParametersError("Parameter 'delimiter' must be one of ',', ';', '\\t', '|', or empty.")
            return {"use_header": use_header, "delimiter": delimiter}

        if operation == "txt_cleanup":
            line_endings = str(params.get("line_endings") or "lf").lower().strip()
            if line_endings not in {"lf", "crlf"}:
                raise InvalidParametersError("Parameter 'line_endings' must be 'lf' or 'crlf'.")
            case_transform = str(params.get("case_transform") or "none").lower().strip()
            if case_transform not in {"none", "lowercase", "uppercase", "title"}:
                raise InvalidParametersError("Parameter 'case_transform' must be 'none', 'lowercase', 'uppercase', or 'title'.")

            return {
                "line_endings": line_endings,
                "strip_trailing_whitespace": self._parse_bool(params.get("strip_trailing_whitespace"), True),
                "remove_empty_lines": self._parse_bool(params.get("remove_empty_lines"), False),
                "deduplicate_lines": self._parse_bool(params.get("deduplicate_lines"), False),
                "case_transform": case_transform,
            }

        if operation == "txt_to_qr":
            out_fmt = str(params.get("output_format") or "png").lower().strip()
            if out_fmt not in {"png", "svg"}:
                raise InvalidParametersError("Parameter 'output_format' must be 'png' or 'svg'.")
            err = str(params.get("error_correction") or "M").upper().strip()
            if err not in {"L", "M", "Q", "H"}:
                raise InvalidParametersError("Parameter 'error_correction' must be 'L', 'M', 'Q', or 'H'.")
            scale = self._parse_int(params.get("scale", 8), "scale")
            border = self._parse_int(params.get("border", 4), "border")
            if scale < 2 or scale > 20:
                raise InvalidParametersError("Parameter 'scale' must be between 2 and 20.")
            if border < 1 or border > 10:
                raise InvalidParametersError("Parameter 'border' must be between 1 and 10.")
            return {"output_format": out_fmt, "error_correction": err, "scale": scale, "border": border}

        if operation == "files_to_zip":
            total_files = 1 + additional_input_count
            if total_files > self._settings.max_merge_files:
                raise InvalidParametersError(
                    f"Cannot archive more than {self._settings.max_merge_files} files at once."
                )
            return {}

        return {}

    def execute(self, task: EngineExecutionInput) -> EngineExecutionOutput:
        op = task.operation
        task.progress_callback(15, f"Starting {op}")

        if task.cancel_check():
            raise UnsupportedConversionError("Job was cancelled prior to execution.")

        if op in {"docx_to_pdf", "pptx_to_pdf", "xlsx_to_pdf"}:
            task.progress_callback(35, "Invoking LibreOffice headless converter")
            pdf_path, pdf_meta = self._libreoffice.convert_to_pdf(
                input_path=task.primary_input_path,
                input_extension=task.primary_format,
                workdir=task.workdir,
                cancel_check=task.cancel_check,
            )
            out_name = build_output_filename(task.primary_original_name, "pdf")
            final_path = task.workdir / out_name
            pdf_path.replace(final_path)
            validate_output_artifact(final_path, "pdf")
            return EngineExecutionOutput(
                output_path=final_path,
                output_format="pdf",
                output_mime=_OUTPUT_MIME_BY_FORMAT["pdf"],
                output_filename=out_name,
                metadata=pdf_meta,
            )

        if op == "txt_to_pdf":
            task.progress_callback(45, "Rendering plain text to paginated PDF")
            out_path, meta = self._pdf_ops.txt_to_pdf(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                page_size=str(task.parameters.get("page_size", "a4")),
                font_size=int(task.parameters.get("font_size", 11)),
                monospace=bool(task.parameters.get("monospace", False)),
            )
            validate_output_artifact(out_path, "pdf")
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="pdf",
                output_mime=_OUTPUT_MIME_BY_FORMAT["pdf"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "pdf_to_txt":
            task.progress_callback(45, "Extracting text from PDF pages")
            out_path, meta = self._pdf_ops.pdf_to_txt(
                task.primary_input_path, task.workdir, task.primary_original_name
            )
            validate_output_artifact(out_path, "txt")
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="txt",
                output_mime=_OUTPUT_MIME_BY_FORMAT["txt"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "pdf_to_docx":
            task.progress_callback(40, "Converting PDF structure to DOCX")
            out_path, meta = self._pdf_ops.pdf_to_docx(
                task.primary_input_path, task.workdir, task.primary_original_name
            )
            validate_output_artifact(out_path, "docx")
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="docx",
                output_mime=_OUTPUT_MIME_BY_FORMAT["docx"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op in {"pdf_to_png", "pdf_to_jpg"}:
            target_img = "png" if op == "pdf_to_png" else "jpg"
            task.progress_callback(40, f"Rendering PDF pages to {target_img.upper()}")
            out_path, actual_fmt, out_name, meta = self._pdf_ops.pdf_to_images(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                image_format=target_img,
                dpi=int(task.parameters.get("dpi", 150)),
                page_ranges=task.parameters.get("page_ranges") or None,
                cancel_check=task.cancel_check,
            )
            validate_output_artifact(out_path, actual_fmt)
            return EngineExecutionOutput(
                output_path=out_path,
                output_format=actual_fmt,
                output_mime=_OUTPUT_MIME_BY_FORMAT[actual_fmt],
                output_filename=out_name,
                metadata=meta,
            )

        if op == "pdf_merge":
            task.progress_callback(45, "Merging PDF documents in order")
            all_paths = [task.primary_input_path, *(item[0] for item in task.additional_inputs)]
            out_path, meta = self._pdf_ops.pdf_merge(
                input_paths=all_paths,
                workdir=task.workdir,
                original_name=task.primary_original_name,
            )
            validate_output_artifact(out_path, "pdf")
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="pdf",
                output_mime=_OUTPUT_MIME_BY_FORMAT["pdf"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "pdf_split":
            task.progress_callback(45, "Splitting PDF across requested page ranges")
            out_path, actual_fmt, out_name, meta = self._pdf_ops.pdf_split(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                page_ranges=str(task.parameters.get("page_ranges", "")),
            )
            validate_output_artifact(out_path, actual_fmt)
            return EngineExecutionOutput(
                output_path=out_path,
                output_format=actual_fmt,
                output_mime=_OUTPUT_MIME_BY_FORMAT[actual_fmt],
                output_filename=out_name,
                metadata=meta,
            )

        if op == "pdf_extract_pages":
            task.progress_callback(45, "Extracting selected pages into new PDF")
            out_path, meta = self._pdf_ops.pdf_extract_pages(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                page_ranges=str(task.parameters.get("page_ranges", "")),
            )
            validate_output_artifact(out_path, "pdf")
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="pdf",
                output_mime=_OUTPUT_MIME_BY_FORMAT["pdf"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "pdf_rotate":
            task.progress_callback(45, "Rotating PDF pages")
            out_path, meta = self._pdf_ops.pdf_rotate(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                angle=int(task.parameters.get("angle", 90)),
                page_ranges=task.parameters.get("page_ranges") or None,
            )
            validate_output_artifact(out_path, "pdf")
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="pdf",
                output_mime=_OUTPUT_MIME_BY_FORMAT["pdf"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "pdf_compress":
            task.progress_callback(45, "Compressing PDF streams and images")
            out_path, meta = self._pdf_ops.pdf_compress(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                profile=str(task.parameters.get("profile", "medium")),
            )
            validate_output_artifact(out_path, "pdf")
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="pdf",
                output_mime=_OUTPUT_MIME_BY_FORMAT["pdf"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "pdf_encrypt":
            task.progress_callback(45, "Applying password encryption to PDF")
            out_path, meta = self._pdf_ops.pdf_encrypt(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                user_password=str(task.parameters.get("user_password", "")),
                owner_password=task.parameters.get("owner_password") or None,
                encryption_level=str(task.parameters.get("encryption_level", "aes256")),
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="pdf",
                output_mime=_OUTPUT_MIME_BY_FORMAT["pdf"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "pdf_decrypt":
            task.progress_callback(45, "Decrypting password-protected PDF")
            out_path, meta = self._pdf_ops.pdf_decrypt(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                password=str(task.parameters.get("password", "")),
            )
            validate_output_artifact(out_path, "pdf")
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="pdf",
                output_mime=_OUTPUT_MIME_BY_FORMAT["pdf"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "pdf_metadata":
            task.progress_callback(50, "Inspecting PDF document metadata")
            out_path, meta = self._pdf_ops.pdf_metadata(
                task.primary_input_path, task.workdir, task.primary_original_name
            )
            validate_output_artifact(out_path, "json")
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="json",
                output_mime=_OUTPUT_MIME_BY_FORMAT["json"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "xlsx_to_csv":
            task.progress_callback(45, "Exporting Excel worksheets to CSV")
            out_path, actual_fmt, out_name, meta = self._office_ops.xlsx_to_csv(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                sheet_name=task.parameters.get("sheet_name") or None,
            )
            validate_output_artifact(out_path, actual_fmt)
            return EngineExecutionOutput(
                output_path=out_path,
                output_format=actual_fmt,
                output_mime=_OUTPUT_MIME_BY_FORMAT[actual_fmt],
                output_filename=out_name,
                metadata=meta,
            )

        if op == "csv_to_xlsx":
            task.progress_callback(45, "Converting CSV rows into XLSX workbook")
            out_path, meta = self._office_ops.csv_to_xlsx(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                sheet_name=task.parameters.get("sheet_name") or None,
                delimiter=task.parameters.get("delimiter") or None,
            )
            validate_output_artifact(out_path, "xlsx")
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="xlsx",
                output_mime=_OUTPUT_MIME_BY_FORMAT["xlsx"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "xlsx_metadata":
            task.progress_callback(50, "Inspecting Excel workbook structure")
            out_path, meta = self._office_ops.xlsx_metadata(
                task.primary_input_path, task.workdir, task.primary_original_name
            )
            validate_output_artifact(out_path, "json")
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="json",
                output_mime=_OUTPUT_MIME_BY_FORMAT["json"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "docx_to_txt":
            task.progress_callback(50, "Extracting text from Word document")
            out_path, meta = self._office_ops.docx_to_txt(
                task.primary_input_path, task.workdir, task.primary_original_name
            )
            validate_output_artifact(out_path, "txt")
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="txt",
                output_mime=_OUTPUT_MIME_BY_FORMAT["txt"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "docx_metadata":
            task.progress_callback(50, "Inspecting Word document metadata")
            out_path, meta = self._office_ops.docx_metadata(
                task.primary_input_path, task.workdir, task.primary_original_name
            )
            validate_output_artifact(out_path, "json")
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="json",
                output_mime=_OUTPUT_MIME_BY_FORMAT["json"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "pdf_page_numbers":
            task.progress_callback(45, "Adding page numbers to PDF")
            out_path, meta = self._pdf_ops.pdf_page_numbers(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                position=str(task.parameters.get("position", "bottom_center")),
                number_format=str(task.parameters.get("number_format", "n_of_total")),
                start_number=int(task.parameters.get("start_number", 1)),
                font_size=int(task.parameters.get("font_size", 10)),
                page_ranges=task.parameters.get("page_ranges") or None,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="pdf",
                output_mime=_OUTPUT_MIME_BY_FORMAT["pdf"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "pdf_watermark":
            task.progress_callback(45, "Applying watermark to PDF")
            out_path, meta = self._pdf_ops.pdf_watermark(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                text=str(task.parameters.get("text", "CONFIDENTIAL")),
                position=str(task.parameters.get("position", "diagonal")),
                opacity=float(task.parameters.get("opacity", 0.25)),
                font_size=int(task.parameters.get("font_size", 42)),
                page_ranges=task.parameters.get("page_ranges") or None,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="pdf",
                output_mime=_OUTPUT_MIME_BY_FORMAT["pdf"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "pdf_reorder_pages":
            task.progress_callback(45, "Reordering PDF pages")
            out_path, meta = self._pdf_ops.pdf_reorder_pages(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                page_order=str(task.parameters.get("page_order", "")),
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="pdf",
                output_mime=_OUTPUT_MIME_BY_FORMAT["pdf"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "pdf_extract_images":
            task.progress_callback(45, "Extracting embedded images from PDF")
            out_path, actual_fmt, out_name, meta = self._pdf_ops.pdf_extract_images(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                max_images=self._settings.max_archive_entries,
                max_total_bytes=self._settings.max_archive_uncompressed_bytes,
            )
            validate_output_artifact(out_path, actual_fmt)
            return EngineExecutionOutput(
                output_path=out_path,
                output_format=actual_fmt,
                output_mime=_OUTPUT_MIME_BY_FORMAT[actual_fmt],
                output_filename=out_name,
                metadata=meta,
            )

        if op == "pdf_to_html":
            task.progress_callback(45, "Converting PDF pages to HTML")
            out_path, meta = self._pdf_ops.pdf_to_html(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
            )
            validate_output_artifact(out_path, "html")
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="html",
                output_mime=_OUTPUT_MIME_BY_FORMAT["html"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "html_to_pdf":
            task.progress_callback(45, "Sanitizing and converting HTML to PDF")
            out_path, meta = self._pdf_ops.html_to_pdf(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                page_size=str(task.parameters.get("page_size", "a4")),
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="pdf",
                output_mime=_OUTPUT_MIME_BY_FORMAT["pdf"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "pptx_to_txt":
            task.progress_callback(45, "Extracting text from PowerPoint slides")
            out_path, meta = self._office_ops.pptx_to_txt(
                task.primary_input_path, task.workdir, task.primary_original_name
            )
            validate_output_artifact(out_path, "txt")
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="txt",
                output_mime=_OUTPUT_MIME_BY_FORMAT["txt"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "pptx_metadata":
            task.progress_callback(50, "Inspecting PowerPoint metadata")
            out_path, meta = self._office_ops.pptx_metadata(
                task.primary_input_path, task.workdir, task.primary_original_name
            )
            validate_output_artifact(out_path, "json")
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="json",
                output_mime=_OUTPUT_MIME_BY_FORMAT["json"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "json_format":
            task.progress_callback(45, "Formatting JSON data")
            out_path, meta = self._util_ops.json_format(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                mode=str(task.parameters.get("mode", "pretty")),
                indent=int(task.parameters.get("indent", 2)),
                sort_keys=bool(task.parameters.get("sort_keys", False)),
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="json",
                output_mime=_OUTPUT_MIME_BY_FORMAT["json"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "json_to_csv":
            task.progress_callback(45, "Converting JSON objects to CSV")
            out_path, meta = self._util_ops.json_to_csv(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
            )
            validate_output_artifact(out_path, "csv")
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="csv",
                output_mime=_OUTPUT_MIME_BY_FORMAT["csv"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "csv_to_json":
            task.progress_callback(45, "Streaming CSV rows into JSON")
            out_path, meta = self._util_ops.csv_to_json(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                use_header=bool(task.parameters.get("use_header", True)),
                delimiter=str(task.parameters.get("delimiter", "")),
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="json",
                output_mime=_OUTPUT_MIME_BY_FORMAT["json"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "txt_cleanup":
            task.progress_callback(45, "Cleaning and normalizing text")
            out_path, meta = self._util_ops.txt_cleanup(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                line_endings=str(task.parameters.get("line_endings", "lf")),
                strip_trailing_whitespace=bool(task.parameters.get("strip_trailing_whitespace", True)),
                remove_empty_lines=bool(task.parameters.get("remove_empty_lines", False)),
                deduplicate_lines=bool(task.parameters.get("deduplicate_lines", False)),
                case_transform=str(task.parameters.get("case_transform", "none")),
            )
            validate_output_artifact(out_path, "txt")
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="txt",
                output_mime=_OUTPUT_MIME_BY_FORMAT["txt"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "txt_to_qr":
            task.progress_callback(50, "Generating QR code")
            out_path, actual_fmt, meta = self._util_ops.txt_to_qr(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                output_format=str(task.parameters.get("output_format", "png")),
                error_correction=str(task.parameters.get("error_correction", "M")),
                scale=int(task.parameters.get("scale", 8)),
                border=int(task.parameters.get("border", 4)),
            )
            validate_output_artifact(out_path, actual_fmt)
            return EngineExecutionOutput(
                output_path=out_path,
                output_format=actual_fmt,
                output_mime=_OUTPUT_MIME_BY_FORMAT[actual_fmt],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "files_to_zip":
            task.progress_callback(50, "Creating compressed ZIP archive")
            out_path, meta = self._util_ops.files_to_zip(
                primary_path=task.primary_input_path,
                primary_name=task.primary_original_name,
                additional_inputs=task.additional_inputs,
                workdir=task.workdir,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="zip",
                output_mime=_OUTPUT_MIME_BY_FORMAT["zip"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "zip_inspect":
            task.progress_callback(50, "Inspecting ZIP archive contents safely")
            out_path, meta = self._util_ops.zip_inspect(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="json",
                output_mime=_OUTPUT_MIME_BY_FORMAT["json"],
                output_filename=out_path.name,
                metadata=meta,
            )

        raise UnsupportedConversionError(f"Operation '{op}' is not supported by DocumentProcessingEngine.")
