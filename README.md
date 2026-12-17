# Universal Digital Utility Workspace

A modular, security-first backend platform and minimal verification frontend for file inspection, dynamic capability discovery, asynchronous document processing, and expiring temporary storage.

## Product Scope (Current Release)

This release delivers the **Document Processing Engine**, **Phase 2 Image Processing Engine**, and **Phase 3 Media Processing Engine** on top of the modular backend, capability registry, worker queue, and local expiring storage, while keeping provider-agnostic integration points ready for the future AI Engine.

### Implemented & Working Operations (Zero External Binary Dependencies)

#### PDF, Office & Document Operations

| Input Format | Operation ID | Output | Notes & Limitations |
| --- | --- | --- | --- |
| PDF | `pdf_to_docx` | `.docx` | Layout reconstruction via `pdf2docx` is best-effort; complex multi-column/scanned layouts may vary. |
| PDF | `pdf_to_txt` | `.txt` | Extracts selectable text page-by-page via PyMuPDF; flags scanned/image-only PDFs in metadata. |
| PDF | `pdf_to_png` | `.png` / `.zip` | Renders pages (`dpi` 72–300, optional `page_ranges`, capped by `MAX_PDF_PAGES_RENDER`); multi-page outputs return `.zip`. |
| PDF | `pdf_to_jpg` | `.jpg` / `.zip` | Renders pages as JPEG; single page returns `.jpg`, multi-page returns `.zip`. |
| PDF | `pdf_merge` | `.pdf` | Combines 2+ session-owned PDFs preserving exact input page order (`MAX_MERGE_FILES`). |
| PDF | `pdf_split` | `.pdf` / `.zip` | Splits PDF by validated 1-based inclusive `page_ranges` (e.g. `1-2, 4`); multi-range returns `.zip`. |
| PDF | `pdf_extract_pages` | `.pdf` | Extracts selected pages/ranges (`page_ranges`, e.g. `3, 1-2`) into a single PDF in the specified order. |
| PDF | `pdf_reorder_pages` | `.pdf` | Rearranges or reverses PDF pages (`page_order`, e.g. `4, 2, 1` or `5-1`). |
| PDF | `pdf_rotate` | `.pdf` | Rotates all or selected pages (`page_ranges`) clockwise by `angle` (`90`, `180`, `270`). |
| PDF | `pdf_page_numbers` | `.pdf` | Stamps page numbers (`number`, `n_of_total`, `page_n_of_total`) in header/footer positions with configurable `start_number`, `font_size`, and `page_ranges`. |
| PDF | `pdf_watermark` | `.pdf` | Overlays translucent `diagonal`, `center`, `header`, or `footer` text watermarks (`opacity`, `font_size`, `page_ranges`). |
| PDF | `pdf_extract_images` | `.png`/`.jpg` / `.zip` | Extracts embedded raster images from PDF pages (single image directly, multiple as `.zip`). |
| PDF | `pdf_to_html` | `.html` | Exports PDF content as a standalone UTF-8 HTML document; complex magazine layouts may simplify. |
| PDF | `pdf_compress` | `.pdf` | Configurable `profile`: `low` (lossless deflate/object cleanup), `medium` (default, 150 DPI / Q80 image rewrite), `high` (96 DPI / Q60). Text-only or already-compact PDFs may show minimal reduction. |
| PDF | `pdf_encrypt` | `.pdf` | Protects PDF with AES password encryption (`aes256` default or `aes128`). Passwords are redacted in responses and scrubbed after execution. |
| PDF (encrypted) | `pdf_decrypt` | `.pdf` | Unlocks password-protected PDFs when the caller supplies the valid `password`. Encrypted uploads expose only `pdf_decrypt` until unlocked. |
| PDF | `pdf_metadata` | `.json` | Reports page count, dimensions, encryption state, bookmarks, and PDF metadata. |
| HTML | `html_to_pdf` | `.pdf` | Sanitizes static HTML (stripping scripts, event handlers, and external URLs) and renders offline to PDF (`page_size`: `a4`/`letter`). |
| TXT | `txt_to_pdf` | `.pdf` | Renders UTF-8/UTF-16/CP1252 plain text into paginated PDF (`page_size`: `a4`/`letter`, `font_size`: 8–24, `monospace`: bool). Plain text only; rare glyphs outside bundled fonts may vary. |
| XLSX | `xlsx_to_csv` | `.csv` / `.zip` | Exports a named `sheet_name` as `.csv` or all worksheets as `.zip` preserving sheet names. |
| CSV | `csv_to_xlsx` | `.xlsx` | Streaming CSV-to-XLSX writer with delimiter auto-detection/override, sheet naming, and OpenXML `<dimension>` injection. |
| XLSX | `xlsx_metadata` | `.json` | Lists worksheet names, row/column dimensions, visibility, and workbook properties. |
| DOCX | `docx_to_txt` | `.txt` | Extracts paragraphs and table rows into UTF-8 text. |
| DOCX | `docx_metadata` | `.json` | Reports core properties, paragraph/table/section counts, and word count estimate. |
| PPTX | `pptx_to_txt` | `.txt` | Extracts slide headings, text frames, tables, and speaker notes into UTF-8 text. |
| PPTX | `pptx_metadata` | `.json` | Reports slide count, shape count, speaker-notes slides, slide dimensions, and core properties. |

#### Data, Text, QR Code & Safe Archive Utilities

| Input Format | Operation ID | Output | Notes & Limitations |
| --- | --- | --- | --- |
| JSON | `json_format` | `.json` | Validates and formats (`pretty` 2/4-space indent + optional `sort_keys`) or `minify`. |
| JSON | `json_to_csv` | `.csv` | Exports non-empty JSON object arrays (`[{...}]`) to UTF-8 CSV (nested dict/list values serialize as JSON). |
| CSV | `csv_to_json` | `.json` | Streams CSV rows into a structured JSON array (`use_header` object mode or array-of-arrays, delimiter auto-detect/override). |
| TXT | `txt_cleanup` | `.txt` | Streaming cleanup (`line_endings`: `lf`/`crlf`, `strip_trailing_whitespace`, `remove_empty_lines`, `deduplicate_lines`, `case_transform`). |
| TXT | `txt_to_qr` | `.png` / `.svg` | Encodes text (up to 2,000 chars) into QR codes via `segno` (`output_format`: `png`/`svg`, `error_correction`, `scale`, `border`). Direct `.svg` uploads remain blocked for security. |
| Any supported format | `files_to_zip` | `.zip` | Packages 1+ session-owned files (`MAX_MERGE_FILES` / `MAX_ARCHIVE_UNCOMPRESSED_BYTES`) with sanitized filenames into a ZIP archive. |
| ZIP | `zip_inspect` | `.json` | Safely validates and inspects archive entries, uncompressed/compressed sizes, and encryption flags (`ZipSlip`/`ZipBomb` guarded; supports inspecting encrypted standard `.zip` headers without decrypting payloads). |

### Office-to-PDF Document Operations (LibreOffice Headless)

| Input Format | Operation ID | Output | External Dependency & Notes |
| --- | --- | --- | --- |
| DOCX | `docx_to_pdf` | `.pdf` | LibreOffice (`soffice`); preserves headings, paragraphs, tables, images, and Unicode. |
| PPTX | `pptx_to_pdf` | `.pdf` | LibreOffice (`soffice`); preserves slides, tables, images, and Unicode. |
| XLSX | `xlsx_to_pdf` | `.pdf` | LibreOffice (`soffice`); evaluates formulas and exports all worksheets. Unstyled narrow default columns may wrap/truncate cell text. |

Executable discovery checks `LIBREOFFICE_PATH` (file or directory), `PATH` (`soffice.com`, `soffice`, `libreoffice`), standard Windows/Linux/macOS install locations, and the Windows Registry. When LibreOffice is not installed, `GET /api/v1/health` and capability endpoints dynamically report these operations as `unavailable` with `missing_dependencies: ["libreoffice"]`, and job submission returns `503 MISSING_DEPENDENCY`. Once installed, all three operations automatically transition to `available`.

### Image Processing Engine Operations (Pillow + pillow-heif)

| Input Format | Operation ID | Output | Notes & Limitations |
| --- | --- | --- | --- |
| PNG | `png_to_jpg` | `.jpg` | Flattens alpha transparency onto configurable `background_color` (default `#FFFFFF`); preserves EXIF orientation and dimensions. |
| JPG | `jpg_to_png` | `.png` | Lossless PNG conversion preserving EXIF orientation and dimensions. |
| WEBP | `webp_to_png` | `.png` | Preserves alpha transparency, dimensions, and EXIF orientation. |
| WEBP | `webp_to_jpg` | `.jpg` | Converts WebP to JPEG flattening alpha onto `background_color` with configurable `quality`. |
| PNG | `png_to_webp` | `.webp` | Preserves alpha transparency; configurable `quality` (1–100) and `lossless` flag. |
| JPG | `jpg_to_webp` | `.webp` | Preserves EXIF orientation and dimensions; configurable `quality` (1–100). |
| HEIC / HEIF | `heic_to_jpg` | `.jpg` | Requires `pillow-heif`; normalizes EXIF orientation and composites alpha onto `background_color`. |
| HEIC / HEIF | `heic_to_png` | `.png` | Requires `pillow-heif`; lossless PNG preserving alpha and EXIF orientation. |
| TIFF | `tiff_to_png` | `.png` | Converts TIFF into lossless PNG preserving dimensions and EXIF orientation. |
| TIFF | `tiff_to_jpg` | `.jpg` | Converts TIFF to JPEG flattening alpha onto `background_color` with configurable `quality`. |
| JPG, PNG, WEBP | `image_compress` | same as input | Configurable `quality` (JPG/WebP), `optimize`, and `lossless` (WebP). Preserves original bytes if re-encoding would increase file size. |
| JPG, PNG, WEBP, HEIC, TIFF | `image_resize` | same as input | Resize by `width`/`height` or `scale_percent` with `maintain_aspect_ratio` lock and `resampling` (`lanczos`, `bicubic`, `bilinear`, `nearest`). |
| JPG, PNG, WEBP, HEIC, TIFF | `image_crop` | same as input | Validated pixel coordinates (`left`, `top`, `right`, `bottom`) against display dimensions. |
| JPG, PNG, WEBP, HEIC, TIFF | `image_rotate` | same as input | Clockwise rotation (`-359` to `359`, non-zero); exact lossless transpose for 90/180/270°. |
| JPG, PNG, WEBP, HEIC, TIFF | `image_flip` | same as input | Mirror `horizontal` or `vertical`. |
| JPG, PNG, WEBP, HEIC, TIFF | `image_metadata` | `.json` | Reports format, raw/display dimensions, color mode, file size, alpha, DPI, frames, and sanitized EXIF tags (no host paths). |
| JPG, PNG, WEBP, HEIC, TIFF | `image_strip_exif` | same as input | Bakes EXIF orientation into pixels and removes EXIF/metadata chunks (`exif_tag_count_after: 0`). |
| JPG, PNG, WEBP, HEIC, TIFF | `image_to_pdf` | `.pdf` | Converts image into a single-page PDF (`page_size`: `fit`, `a4`, or `letter`). |
| JPG, PNG, WEBP, HEIC, TIFF | `image_watermark` | same as input | Overlays customizable text watermark (`bottom_right`, `bottom_left`, `top_right`, `top_left`, `center`, `tile`) with `opacity`, `font_size`, and `color`. |
| JPG, PNG, WEBP, HEIC, TIFF | `image_filter` | same as input | Applies lightweight filters (`none`, `grayscale`, `sepia`, `blur`, `sharpen`, `invert`) and `brightness`/`contrast`/`saturation`/`sharpness` preserving alpha. |
| JPG, PNG, WEBP, HEIC, TIFF | `images_to_gif` | `.gif` | Combines 2–50 uploaded images (`additional_file_ids`) into an animated GIF with `frame_duration_ms`, `loop_count`, and `max_width`. |

### Media Processing Engine Operations (FFmpeg + FFprobe)

| Input Format | Operation ID | Output | Notes & Limitations |
| --- | --- | --- | --- |
| MP4 | `mp4_to_webm` | `.webm` | Transcodes to VP9 + Opus (when audio is present); lossy encoding, configurable `crf` and `audio_bitrate_kbps`. |
| MOV | `mov_to_mp4` | `.mp4` | Transcodes QuickTime to H.264 + AAC (`+faststart`); configurable `crf` and `audio_bitrate_kbps`. |
| MP4, MOV, MKV, WEBM | `video_compress` | same as input | Compression `profile` (`low`/`medium`/`high`), optional `target_bitrate_kbps`, `max_width`/`max_height`, `preserve_audio` (default `true`). Preserves original bytes if compression increases size at unchanged dimensions/audio; lossy re-encoding can reduce fidelity. |
| MP4, MOV, MKV, WEBM | `video_trim` | same as input | Frame-accurate cut using validated `start_time` and `end_time` or `duration` (`seconds`, `MM:SS`, or `HH:MM:SS`). |
| MP4, MOV, MKV, WEBM | `video_to_mp3` | `.mp3` | Extracts audio track to MP3 (`bitrate_kbps` 64–320). Disabled dynamically on silent videos without audio streams. |
| MP4, MOV, MKV, WEBM | `video_thumbnail` | `.jpg` / `.png` | Extracts single video frame at validated `timestamp_seconds` as JPG (`quality` 1–100) or lossless PNG. |
| MP4, MOV, MKV, WEBM | `video_metadata` | `.json` | Extracts duration, dimensions, FPS, video/audio codecs, bitrate, container, file size, and audio streams (no host paths). |
| MP4, MOV, MKV, WEBM | `video_to_gif` | `.gif` | Generates palette-optimized animated GIF from video segment (`start_time`, `duration` capped by `MAX_GIF_DURATION_SECONDS`, `fps`, `max_width`, `loop_count`). |
| MP4, MOV, MKV, WEBM | `video_mute` | same as input | Lossless stream-copy audio removal (`-c:v copy -an`). |
| MP4, MOV, MKV, WEBM | `video_resize` | same as input | Lanczos scaling with even dimension rounding, `maintain_aspect_ratio`, optional `crf`, and audio preservation. |
| MP4, MOV, MKV, WEBM | `video_watermark` | same as input | Composites pre-rendered RGBA PNG text watermark via `overlay` filter (no `drawtext` escaping exposure). |
| MP4, MOV, MKV, WEBM | `video_merge` | `.mp4` | Concatenates 2–`MAX_MEDIA_MERGE_FILES` clips (even mixed containers/silent clips) with A/V normalization (`anullsrc` synthesis for silent inputs). |
| MP4, MOV, MKV, WEBM | `video_extract_frames` | `.zip` | Samples frames at `interval_seconds` into PNG/JPG (`frame_format`) packaged as a ZIP archive (capped by `MAX_VIDEO_EXTRACT_FRAMES`). |
| WAV | `wav_to_mp3` | `.mp3` | Encodes uncompressed WAV to MP3 preserving sample rate and channels (`bitrate_kbps` 64–320). |
| MP3 | `mp3_to_wav` | `.wav` | Decodes MP3 to 16-bit PCM WAV (`sample_rate` optional; default preserves source). |
| M4A / AAC | `m4a_to_mp3` | `.mp3` | Converts M4A/AAC audio to MP3 (`bitrate_kbps` 64–320) preserving sample rate and channels. |
| MP3, AAC / M4A | `audio_compress` | same as input | Configurable `quality` preset (`low`/`medium`/`high`) or explicit `bitrate_kbps` (32–320). Preserves sample rate/channels and avoids transcoding/bloat if target bitrate meets/exceeds source bitrate or increases file size. Lossy re-encoding can reduce fidelity. WAV bitrate compression is omitted because PCM WAV bitrate is fixed by sample rate and bit depth. |
| MP3, WAV, AAC / M4A | `audio_metadata` | `.json` | Extracts duration, codec, bitrate, sample rate, channels, channel layout, container, and file size. |
| MP3, WAV, AAC / M4A | `audio_trim` | same as input | Time-accurate trim (`start_time` + `end_time` or `duration`), preserving `.m4a`/container metadata. |
| MP3, WAV, AAC / M4A | `audio_merge` | `.mp3` / `.wav` | Concatenates 2–`MAX_MEDIA_MERGE_FILES` heterogeneous audio files with sample-rate/channel normalization. |
| MP3, WAV, AAC / M4A | `audio_volume` | same as input | Scales loudness via `volume_percent` (10–400%) or `gain_db` (-30 to +20 dB). |
| MP3, WAV, AAC / M4A | `audio_speed` | same as input | Adjusts tempo (`speed` 0.5x–2.0x via FFmpeg `atempo`) preserving pitch. |

### Deferred & Planned Operations (Not Implemented in Non-AI Phase)

- **Image Engine (`app/engines/images/`)**: `image_remove_background`, `image_upscale` (`availability_status: "planned"`, `implemented=False`). Deferred intentionally because reliable general-subject alpha matting and super-resolution require neural segmentation/SR models rather than misleading heuristics or plain bicubic resizing.
- **AI Engine (`app/engines/ai/`)**: Provider-independent interface (`GoogleGeminiProvider`, `MistralProvider`, `GrokProvider`) with explicit user-consent checks (`availability_status: "planned"`, disabled by default).

## Technology Stack

- **Runtime**: Python 3.12+
- **API Framework**: FastAPI, Pydantic v2, Pydantic Settings, Uvicorn
- **Persistence**: SQLAlchemy 2.x, Alembic (SQLite with WAL mode for zero-config local dev; PostgreSQL-compatible)
- **Processing**: PyMuPDF (`pymupdf`), `pypdf`, `pdf2docx`, `python-docx`, `python-pptx`, `openpyxl`, `segno` (QR codes), `Pillow`, `pillow-heif`, LibreOffice headless (`soffice`), FFmpeg & FFprobe (`ffmpeg` / `ffprobe`)
- **Storage**: `LocalStorageBackend` with opaque UUID keys (abstracted for future S3 / Cloudflare R2 via `S3StorageBackend`)
- **Testing**: Pytest, FastAPI `TestClient` / HTTPX
- **Verification UI**: Lightweight static HTML/CSS/ES-module testing console (`frontend/`)

## Quick Start

### 1. Environment & Dependencies

```powershell
# From repository root:
uv venv --python 3.12 backend\.venv
uv pip install --python backend\.venv\Scripts\python.exe -r backend\requirements.txt
backend\.venv\Scripts\python.exe scripts\setup.py
backend\.venv\Scripts\python.exe scripts\check_dependencies.py
```

### 2. Installing LibreOffice on Windows (Required for DOCX/PPTX/XLSX → PDF)

Run in an elevated (Administrator) PowerShell terminal:

```powershell
winget install --id TheDocumentFoundation.LibreOffice --accept-source-agreements --accept-package-agreements
```

Or download and install the Windows x86_64 `.msi` installer from `https://www.libreoffice.org/download/download-libreoffice/`.
Verify discovery after installation:

```powershell
backend\.venv\Scripts\python.exe scripts\check_dependencies.py
```

*(If installed to a non-standard directory, set `LIBREOFFICE_PATH` in `backend/.env` to the directory or `soffice.com` / `soffice.exe` path.)*

### 3. Start the Backend API Server

```powershell
cd backend
.\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000
```

Open Swagger UI at `http://127.0.0.1:8000/docs` or ReDoc at `http://127.0.0.1:8000/redoc`.

### 4. Start the Dedicated Background Worker (Separate Terminal)

```powershell
cd backend
.\.venv\Scripts\python.exe -m app.workers.worker
```

### 5. Start the Minimal Verification Frontend (Separate Terminal)

```powershell
python -m http.server 3000 --directory frontend
```

### 6. Run Automated Tests

```powershell
cd backend
.\.venv\Scripts\python.exe -m pytest -v -rs
```

## Documentation

- [Architecture Guide](docs/ARCHITECTURE.md)
- [REST API Reference](docs/API.md)
- [Security Architecture & Production Checklist](docs/SECURITY.md)
- [Development Guide](docs/DEVELOPMENT.md)

## Known Limitations

- **Office-to-PDF conversions** (`docx_to_pdf`, `pptx_to_pdf`, `xlsx_to_pdf`) require LibreOffice (`soffice`) to be installed separately on the host.
- **PDF-to-DOCX & PDF-to-HTML** (`pdf_to_docx`, `pdf_to_html`): reconstruction is best-effort and may simplify complex multi-column magazine layouts or scanned documents.
- **HTML-to-PDF** (`html_to_pdf`): renders static offline HTML/CSS via PyMuPDF `Story`; JavaScript, event handlers, and external `http(s)://`/`file://` links are intentionally stripped.
- **PDF compression** (`pdf_compress`): `low` uses lossless object/deflate cleanup; `medium`/`high` downsample and JPEG-recompress raster images (lossy). Text-only or pre-compressed PDFs may see negligible size change.
- **TXT-to-PDF** renders plain text using standard fonts without rich styling; rare glyphs outside bundled font coverage may vary.
- **Deferred formats & unsafe uploads**: Recognized BMP and direct GIF uploads are accepted only with `is_supported: false` (upload inspection metadata only; no processing jobs allowed), whereas direct `.svg` uploads are immediately rejected on upload (`400 UNSUPPORTED_FORMAT`) for XSS/XML safety. `images_to_gif` and `video_to_gif` produce `.gif` outputs, and `txt_to_qr` produces controlled `.svg`/`.png` outputs. `image_remove_background`, `image_upscale`, OCR, and AI utilities remain `planned` (`implemented=False`).
- **Media conversions & compression**: `video_compress` and `audio_compress` perform lossy re-encoding when size shrinks; if output bloats or target audio bitrate >= source bitrate, original bytes are preserved. `audio_speed` uses single-stage FFmpeg `atempo` constrained to `0.5x–2.0x`.
- **Anonymous sessions** associate uploads and jobs via `X-Session-Token` rather than full user accounts.
- **Rate limiting** uses a bounded in-process sliding window (`InMemoryRateLimiter`, `max_buckets=10,000`) keyed by client IP and session ID for single-instance development.
- **Pre-ingestion malware screening**: Configurable adapter (`MALWARE_SCANNER_BACKEND=disabled|clamav|command`) defaults to `disabled` in local development so zero extra daemons are required; configure ClamAV (`clamd` `INSTREAM`) or an external CLI scanner before public deployment.

## Licensing & Dependency Considerations

- **FFmpeg (`9.1-essentials_build-www.gyan.dev`)**: compiled with `--enable-gpl --enable-version3` (**GPLv3+** license, driven by encoders such as `libx264`). Backend invokes `ffmpeg`/`ffprobe` strictly out-of-process (`shell=False`), never linking `libav*` C libraries into Python. Commercial distributions bundling binaries with proprietary code should substitute an **LGPL** build (`--disable-gpl`, without `--enable-version3`) and evaluate codec patent licensing as needed.
- **PyMuPDF (`2.2`)**: dual-licensed under **AGPLv3** and commercial licenses (Artifex). Open-source deployments or commercial deployments must comply with AGPLv3 terms or obtain a commercial license when required.
- **Commercial-friendly libraries**: `segno` (`1.6.6`, **BSD-3-Clause**), `cryptography` (**Apache-2.0 / BSD-3-Clause**), `pypdf` (**BSD-3-Clause**), `Pillow` (**HPND**), `python-docx` / `python-pptx` / `openpyxl` / `pdf2docx` (**MIT**), `pillow-heif` (**LGPL-3.0**, wraps `libheif`). Unused `pandas` was removed from `requirements.txt`.

## License

MIT License — see [LICENSE](LICENSE).
