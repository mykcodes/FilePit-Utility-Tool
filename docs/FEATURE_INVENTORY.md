# Backend Feature Inventory

**Audit Date:** 2026-12-16  
**Status:** Feature Freeze Baseline (Code Inspection Snapshot — No Application Code Modified)  
**Source Authority:** Audited directly from `backend/app/` (`EngineRegistry`, `OperationSpec` declarations, `validate_parameters`, `execute`, API routers, detection/validation services, and worker/storage modules).

---

## 1. Executive Summary

| Metric | Count | Notes |
| --- | --- | --- |
| Registered Processing Engines | 4 | `document`, `image`, `media`, `ai` |
| Total Registered Operations (`EngineRegistry`) | **84** | Verified via `create_default_registry(Settings())` |
| Implemented & Active Operations (`implemented=True`) | **79** | All 79 have active `execute()` handlers and `validate_parameters()` support |
| Planned / Deferred Operations (`implemented=False`) | **5** | 2 Image (`image_remove_background`, `image_upscale`), 3 AI (`ai_*`) |
| Experimental / Partially Wired Handlers | **0** | No orphaned or half-wired active operations |
| Versioned API Endpoints (`/api/v1`) | **14** | Plus `/docs`, `/redoc`, `/api/v1/openapi.json` |

---

## 2. Core Platform Infrastructure & API Surface

### 2.1 Versioned HTTP Endpoints (`/api/v1`)

| Group | Method & Path | Module | Purpose & Access Control |
| --- | --- | --- | --- |
| Health | `GET /api/v1/health` | `app/api/v1/health.py` | Public; reports DB, storage, active worker heartbeats (`max_age=30s`), and live status of 12 dependencies |
| Uploads | `POST /api/v1/uploads` | `app/api/v1/uploads.py` | Streams `64 KiB` chunks; creates or reuses `X-Session-Token`; inspects signature/metadata; stores under UUID key |
| Files | `GET /api/v1/files` | `app/api/v1/files.py` | `X-Session-Token`; lists non-expired, non-deleted session files (`role=upload\|output`) |
| Files | `GET /api/v1/files/{file_id}` | `app/api/v1/files.py` | `X-Session-Token`; returns file metadata + dynamically resolved file capabilities |
| Files | `DELETE /api/v1/files/{file_id}` | `app/api/v1/files.py` | `X-Session-Token`; soft-deletes file and purges object storage (`409` if queued/running job references it) |
| Capabilities | `GET /api/v1/capabilities` | `app/api/v1/capabilities.py` | Public; lists all 84 registered capabilities with live dependency availability and parameter schemas |
| Capabilities | `GET /api/v1/files/{file_id}/capabilities` | `app/api/v1/capabilities.py` | `X-Session-Token`; returns per-file `available_operations` and `unavailable_operations` |
| Jobs | `POST /api/v1/jobs` | `app/api/v1/jobs.py` | `X-Session-Token`; submits single processing job (`QUEUED`), redacting sensitive password fields in response |
| Jobs | `POST /api/v1/jobs/batch` | `app/api/v1/jobs.py` | `X-Session-Token`; atomically validates and queues 1–20 jobs |
| Jobs | `GET /api/v1/jobs` | `app/api/v1/jobs.py` | `X-Session-Token`; lists session jobs (`status`, `limit`, `offset`) |
| Jobs | `GET /api/v1/jobs/{job_id}` | `app/api/v1/jobs.py` | `X-Session-Token`; polls status, progress, errors, and `download_url` when `COMPLETED` |
| Jobs | `POST /api/v1/jobs/{job_id}/cancel` | `app/api/v1/jobs.py` | `X-Session-Token`; cancels `QUEUED` immediately or sets cooperative `cancel_requested=True` on `PROCESSING` |
| Jobs | `POST /api/v1/jobs/{job_id}/retry` | `app/api/v1/jobs.py` | `X-Session-Token`; retries `FAILED` job if `attempt_count < max_attempts` and source files remain valid |
| Downloads | `GET /api/v1/downloads/{file_id}` | `app/api/v1/downloads.py` | `X-Session-Token`; streams `64 KiB` chunks with `X-Content-Type-Options: nosniff`, `Cache-Control: no-store`, RFC 6266 `Content-Disposition` |

### 2.2 Background Execution, Storage, Security & Cleanup

- **Worker Architecture (`app/workers/`)**: Dedicated `WorkerService` polling SQLite (WAL mode) or PostgreSQL via `ThreadPoolExecutor` (`worker_concurrency=2`), claiming jobs atomically via single-statement `UPDATE ... RETURNING` (SQLite) or `FOR UPDATE SKIP LOCKED` (PostgreSQL). Scrubs `SENSITIVE_PARAMETER_KEYS` (`password`, `user_password`, `owner_password`) in DB right after loading snapshot.
- **Recovery & Retention (`recovery.py`, `cleanup_service.py`)**: Startup and periodic recovery re-queues stale `PROCESSING` jobs (`job_stale_timeout_seconds=600`) up to `1 + job_max_retries` (`3` total attempts); periodic cleanup expires `COMPLETED` jobs (`output_retention_seconds=3600`), purges expired storage objects (protecting files tied to active `QUEUED`/`PROCESSING` jobs), sweeps unreferenced keys, and removes stale temp workdirs (`failed_temp_retention_seconds=300`).
- **Storage (`storage/local.py`)**: `LocalStorageBackend` persists objects under opaque UUID keys (`uploads/`, `outputs/`) and isolated per-task `tmp/` workdirs protected by `ensure_within_directory()`.
- **Sessions & Rate Limiting (`dependencies.py`, `middleware.py`, `security.py`)**: Anonymous guest sessions (`X-Session-Token`) stored solely as HMAC-SHA256 hashes; in-memory sliding-window rate limiter (`120/min` global, `30/min` uploads, `30/min` jobs).

---

## 3. Implemented & Active Operations by Engine and Category

> **Job Submission Endpoint (All Active Operations):** `POST /api/v1/jobs` (single) and `POST /api/v1/jobs/batch` (batch) with `X-Session-Token`.

### 3.1 Document Processing Engine (`engine="document"`, 36 Active Operations)

#### A. Office-to-PDF Conversions (Category: `document` | 3 Operations)

| Operation ID | Input(s) | Output | Dependencies | Resource Tier | Limitations & Notes |
| --- | --- | --- | --- | --- | --- |
| `docx_to_pdf` | `docx` | `pdf` | `libreoffice` | heavy | Requires host LibreOffice (`soffice`); legacy `.doc` not supported; uses isolated `%TEMP%\lo_*` profile on deep Windows paths |
| `pptx_to_pdf` | `pptx` | `pdf` | `libreoffice` | heavy | Requires LibreOffice; legacy `.ppt` not supported; subject to `processing_timeout_seconds` (`120s` default) |
| `xlsx_to_pdf` | `xlsx` | `pdf` | `libreoffice` | heavy | Requires LibreOffice; legacy `.xls`/`.csv` direct PDF not enabled; narrow unstyled columns may wrap/truncate |

#### B. PDF Processing & Manipulation (Category: `document` | 17 Operations)

| Operation ID | Input(s) | Output | Multi-Input | Dependencies | Parameters & Key Limitations |
| --- | --- | --- | --- | --- | --- |
| `pdf_to_docx` | `pdf` | `docx` | No | `pymupdf`, `pdf2docx`, `python-docx` | Layout reconstruction via `pdf2docx` is best-effort; complex multi-column tables and scanned PDFs degrade |
| `pdf_to_txt` | `pdf` | `txt` | No | `pymupdf` | Extracts selectable text page-by-page; flags `likely_scanned` in output metadata; no OCR |
| `pdf_to_png` | `pdf` | `png` (or `zip`) | No | `pymupdf`, `pillow` | `dpi` (`72–300`), `page_ranges`; capped at `max_pdf_pages_render` (`100`); multi-page emits `.zip` |
| `pdf_to_jpg` | `pdf` | `jpg` (or `zip`) | No | `pymupdf`, `pillow` | `dpi` (`72–300`), `page_ranges`; capped at `max_pdf_pages_render` (`100`); multi-page emits `.zip` |
| `pdf_merge` | `pdf` | `pdf` | **Yes (min 2, max 20)** | `pypdf`, `pymupdf` | Rejects encrypted PDFs; requires `additional_file_ids` non-empty (`max_merge_files`) |
| `pdf_split` | `pdf` | `pdf` (or `zip`) | No | `pypdf`, `pymupdf` | Required `page_ranges`; 1 range returns `.pdf`, 2+ ranges return `.zip` |
| `pdf_extract_pages` | `pdf` | `pdf` | No | `pypdf`, `pymupdf` | Required `page_ranges`; merges selected pages into single PDF; inverted ranges rejected; duplicates deduplicated |
| `pdf_reorder_pages` | `pdf` | `pdf` | No | `pypdf`, `pymupdf` | Required `page_order` (allows reverse ranges like `5-1` and repeated page numbers) |
| `pdf_rotate` | `pdf` | `pdf` | No | `pymupdf` | Required `angle` (`90`, `180`, `270`); optional `page_ranges` |
| `pdf_page_numbers` | `pdf` | `pdf` | No | `pymupdf` | `position` (6 positions), `number_format` (`number`, `n_of_total`, `page_n_of_total`), `start_number >= 1`, `font_size` (`6–36`), `page_ranges`; standard `helv` font only |
| `pdf_watermark` | `pdf` | `pdf` | No | `pymupdf` | Required `text` (`1–120` chars), `position` (`diagonal`, `center`, `header`, `footer`), `opacity` (`0.05–1.0`), `font_size` (`10–96`), `page_ranges` |
| `pdf_extract_images` | `pdf` | `zip` (or `png`/`jpg`) | No | `pymupdf`, `pillow` | Extracts embedded raster images (`max_archive_entries`, `max_archive_uncompressed_bytes`); converts non-PNG/JPG raster via Pillow to PNG; returns direct image if 1 found, `.zip` if >=2; fails with `422` if PDF has 0 raster images |
| `pdf_to_html` | `pdf` | `html` | No | `pymupdf` | PyMuPDF `page.get_text("html")` wrapper; complex layout fidelity is approximate; no OCR |
| `pdf_compress` | `pdf` | `pdf` | No | `pymupdf` | `profile`: `low` (lossless deflate/cleanup), `medium` (default, 150 DPI / Q80 raster downsampling), `high` (96 DPI / Q60) |
| `pdf_encrypt` | `pdf` | `pdf` | No | `pymupdf` | Required `user_password` (`1–128` chars), optional `owner_password`, `encryption_level` (`aes256`, `aes128`) |
| `pdf_decrypt` | `pdf` | `pdf` | No | `pymupdf` | Required `password` (`1–128` chars); exposed exclusively when uploaded PDF has `encrypted=True` |
| `pdf_metadata` | `pdf` | `json` | No | `pymupdf` | Outputs page count, encryption flag, PDF version, bookmarks, dimensions, `document_info` JSON |

#### C. Word, PowerPoint, Spreadsheet, HTML & Plain Text (Category: `document` | 9 Operations)

| Operation ID | Input(s) | Output | Dependencies | Resource Tier | Limitations & Notes |
| --- | --- | --- | --- | --- | --- |
| `txt_to_pdf` | `txt` | `pdf` | `pymupdf` | light | `page_size` (`a4`/`letter`), `font_size` (`8–24`), `monospace` (bool); loads input via `read_bytes()`; renders HTML-escaped `<pre>` via PyMuPDF `Story` |
| `html_to_pdf` | `html` | `pdf` | `pymupdf` | light | `page_size` (`a4`/`letter`); strips `<script>`, event handlers, `<iframe>`/`<object>`, external `http(s)://`/`file://` links; offline static CSS only; loads input via `read_bytes()` |
| `xlsx_to_csv` | `xlsx` | `csv` (or `zip`) | `openpyxl` | light | Optional `sheet_name`; multi-sheet export without `sheet_name` bundles CSVs into `.zip` |
| `csv_to_xlsx` | `csv` | `xlsx` | `openpyxl` | light | Optional `sheet_name` (`Sheet1` default), `delimiter`; streams via `write_only=True` + streaming `<dimension>` XML injection |
| `xlsx_metadata` | `xlsx` | `json` | `openpyxl` | light | Extracts sheet names, states, `max_row`/`max_column`, workbook core properties |
| `docx_to_txt` | `docx` | `txt` | `python-docx` | light | Extracts paragraphs and table cells into UTF-8 text |
| `docx_metadata` | `docx` | `json` | `python-docx` | light | Reports paragraph/table/section counts, word count estimate, `core_properties` |
| `pptx_to_txt` | `pptx` | `txt` | `python-pptx` | light | Extracts slide titles, text frames, table rows, and speaker notes |
| `pptx_metadata` | `pptx` | `json` | `python-pptx` | light | Reports slide count, shape count, notes count, slide pt dimensions, `core_properties` |

#### D. Data, Text Cleanup, QR & Archive Utilities Registered on `document` Engine (7 Operations)

> Note: Hosted in `DocumentProcessingEngine` (`utilities.py`), categorized under `document`, `image` (`txt_to_qr`), or `archive` (`files_to_zip`, `zip_inspect`).

| Operation ID | Category | Input(s) | Output | Dependencies | Parameters & Limitations |
| --- | --- | --- | --- | --- | --- |
| `json_format` | `document` | `json` | `json` | None | `mode` (`pretty`/`minify`), `indent` (`2`/`4`), `sort_keys` (bool); loads full JSON DOM into memory via `json.load` |
| `json_to_csv` | `document` | `json` | `csv` | None | Requires top-level non-empty JSON array of dicts `[{...}]` (nested dict/list cells serialized as JSON strings); fails `422` on JSON objects/scalars |
| `csv_to_json` | `document` | `csv` | `json` | None | `use_header` (bool), `delimiter`; streams rows line-by-line to JSON array |
| `txt_cleanup` | `document` | `txt` | `txt` | None | `line_endings` (`lf`/`crlf`), `strip_trailing_whitespace`, `remove_empty_lines`, `deduplicate_lines` (in-memory hash set), `case_transform` (`none`/`lowercase`/`uppercase`/`title`); streams lines |
| `txt_to_qr` | `image` | `txt` | `png` (or `svg`) | `segno` | `output_format` (`png`/`svg`), `error_correction` (`L`/`M`/`Q`/`H`), `scale` (`2–20`), `border` (`1–10`); max 2,000 non-empty characters |
| `files_to_zip` | `archive` | 20 supported formats | `zip` | None | `supports_multiple_inputs=True` (works with **1 to `max_merge_files` (20)** files); enforces `max_archive_uncompressed_bytes`; excludes `zip` and unsupported formats |
| `zip_inspect` | `archive` | `zip` | `json` | None | Lists entries, sizes, directory & encryption flags; note upload detection blocks encrypted ZIPs before reaching this operation |

---

### 3.2 Image Processing Engine (`engine="image"`, Category: `image`, 21 Active Operations)

| Group | Operation ID | Input(s) | Output | Dependencies | Parameters & Limitations |
| --- | --- | --- | --- | --- | --- |
| Convert | `png_to_jpg` | `png` | `jpg` | `pillow` | `quality` (`1–100`), `background_color` (RGB hex/name, default `#FFFFFF`); flattens alpha; bakes EXIF orientation |
| Convert | `jpg_to_png` | `jpg` | `png` | `pillow` | None; lossless PNG; bakes EXIF orientation |
| Convert | `webp_to_png` | `webp` | `png` | `pillow` | None; preserves alpha and dimensions |
| Convert | `webp_to_jpg` | `webp` | `jpg` | `pillow` | `quality` (`1–100`), `background_color`; composites alpha onto background |
| Convert | `png_to_webp` | `png` | `webp` | `pillow` | `quality` (`1–100`), `lossless` (bool); preserves alpha |
| Convert | `jpg_to_webp` | `jpg` | `webp` | `pillow` | `quality` (`1–100`) |
| Convert | `heic_to_jpg` | `heic` | `jpg` | `pillow`, `pillow-heif` | `quality` (`1–100`), `background_color`; normalizes EXIF orientation |
| Convert | `heic_to_png` | `heic` | `png` | `pillow`, `pillow-heif` | None; lossless PNG preserving alpha and EXIF orientation |
| Convert | `tiff_to_png` | `tiff` | `png` | `pillow` | None |
| Convert | `tiff_to_jpg` | `tiff` | `jpg` | `pillow` | `quality` (`1–100`), `background_color` |
| Optimize | `image_compress` | `jpg`, `png`, `webp` | `same_as_input` | `pillow` | `quality` (`1–100`), `optimize` (bool), `lossless` (bool, WebP); preserves original bytes if output inflates; **does not accept `heic` or `tiff`** |
| Transform | `image_resize` | `jpg`, `png`, `webp`, `heic`, `tiff` | `same_as_input` | `pillow` (+ `pillow-heif` for HEIC) | `width`/`height` OR `scale_percent` (`1–1000`), `maintain_aspect_ratio`, `resampling` (`lanczos`/`bicubic`/`bilinear`/`nearest`); bounded by `max_image_pixels` (50M) and `max_image_dimension` (16,384) |
| Transform | `image_crop` | `jpg`, `png`, `webp`, `heic`, `tiff` | `same_as_input` | `pillow` (+ `pillow-heif` for HEIC) | Required `left`, `top`, `right`, `bottom` (`0 <= left < right <= display_width`, `0 <= top < bottom <= display_height`) |
| Transform | `image_rotate` | `jpg`, `png`, `webp`, `heic`, `tiff` | `same_as_input` | `pillow` (+ `pillow-heif` for HEIC) | Required `angle` (`-359..359`, non-zero clockwise), `background_color`; exact lossless transpose for 90/180/270 |
| Transform | `image_flip` | `jpg`, `png`, `webp`, `heic`, `tiff` | `same_as_input` | `pillow` (+ `pillow-heif` for HEIC) | Required `direction` (`horizontal` \| `vertical`) |
| Edit | `image_watermark` | `jpg`, `png`, `webp`, `heic`, `tiff` | `same_as_input` | `pillow` (+ `pillow-heif` for HEIC) | Required `text` (`1–120` chars), `position` (6 presets incl. `tile`), `opacity` (`0.05–1.0`), `font_size` (`10–200`), `color`; falls back to Pillow default font if Arial/DejaVu absent |
| Edit | `image_filter` | `jpg`, `png`, `webp`, `heic`, `tiff` | `same_as_input` | `pillow` (+ `pillow-heif` for HEIC) | `preset` (`none`/`grayscale`/`sepia`/`blur`/`sharpen`/`invert`), `brightness`/`contrast` (`0.2–3.0`), `saturation`/`sharpness` (`0.0–3.0`); preserves RGBA alpha band |
| Animate | `images_to_gif` | `jpg`, `png`, `webp`, `heic`, `tiff` | `gif` | `pillow` (+ `pillow-heif` for HEIC) | `supports_multiple_inputs=True` (**min 2, max 50** files); `frame_duration_ms` (`50–5000`), `loop_count` (`0–100`), `max_width` (`64–1920`); flattens transparency onto white canvas |
| Utility | `image_metadata` | `jpg`, `png`, `webp`, `heic`, `tiff` | `json` | `pillow` (+ `pillow-heif` for HEIC) | Extracts format, dimensions, mode, alpha, DPI, frames, sanitized EXIF (skips MakerNote/raw blobs) |
| Utility | `image_strip_exif` | `jpg`, `png`, `webp`, `heic`, `tiff` | `same_as_input` | `pillow` (+ `pillow-heif` for HEIC) | Bakes EXIF orientation into pixels and strips EXIF/metadata chunks (`exif_tag_count_after=0`) |
| Utility | `image_to_pdf` | `jpg`, `png`, `webp`, `heic`, `tiff` | `pdf` | `pillow`, `pymupdf` | `page_size` (`fit`, `a4`, `letter`); single-page PDF |

---

### 3.3 Media Processing Engine (`engine="media"`, 22 Active Operations)

> All operations depend on external `ffmpeg` + `ffprobe` (`ffmpeg` dependency key) and execute via `subprocess.Popen(..., shell=False, stdin=subprocess.DEVNULL)` with `-protocol_whitelist file` and OS-safe process-tree termination on cancel/timeout.

#### A. Video Operations (Category: `video` | 13 Operations)

| Operation ID | Input(s) | Output | Multi-Input | Resource Tier | Parameters & Key Limitations |
| --- | --- | --- | --- | --- | --- |
| `mp4_to_webm` | `mp4` | `webm` | No | heavy | `crf` (`15–55`), `audio_bitrate_kbps` (`64–max_audio_bitrate_kbps`); lossy VP9+Opus; odd dims padded to even |
| `mov_to_mp4` | `mov` | `mp4` | No | heavy | `crf` (`16–35`), `audio_bitrate_kbps`; H.264+AAC (`+faststart`) |
| `video_compress` | `mp4`, `mov`, `mkv`, `webm` | `same_as_input` | No | heavy | `profile` (`low`/`medium`/`high`), `target_bitrate_kbps` (`100–20000`), `max_width`/`max_height` (`16–3840`), `preserve_audio` (bool); preserves original bytes if output inflates without scaling/muting |
| `video_trim` | `mp4`, `mov`, `mkv`, `webm` | `same_as_input` | No | standard | `start_time`, plus strictly one of `end_time` or `duration` (`>= 0.05s`); frame-accurate re-encode |
| `video_to_mp3` | `mp4`, `mov`, `mkv`, `webm` | `mp3` | No | standard | `bitrate_kbps` (`64–320`); hidden from capabilities when `has_audio=False` |
| `video_thumbnail` | `mp4`, `mov`, `mkv`, `webm` | `jpg` (or `png`) | No | light | `timestamp_seconds` (`< duration`), `output_format` (`jpg`/`png`), `quality` (`1–100`) |
| `video_metadata` | `mp4`, `mov`, `mkv`, `webm` | `json` | No | light | FFprobe streams, codecs, FPS, resolution, duration, bitrate (host file path redacted) |
| `video_to_gif` | `mp4`, `mov`, `mkv`, `webm` | `gif` | No | heavy | `start_time`, `duration` (`0.1–max_gif_duration_seconds` [30s], default up to 5s), `fps` (`5–20`), `max_width` (`120–800`), `loop_count` (`0–100`); palettegen/paletteuse |
| `video_mute` | `mp4`, `mov`, `mkv`, `webm` | `same_as_input` | No | light | Stream-copy `-c:v copy -an`; succeeds even on already-silent videos (`had_audio_originally=False`) |
| `video_resize` | `mp4`, `mov`, `mkv`, `webm` | `same_as_input` | No | heavy | `width`, `height` (`16–3840`), `maintain_aspect_ratio`, `crf` (`16–45`); rounds to even dimensions (`yuv420p`) |
| `video_watermark` | `mp4`, `mov`, `mkv`, `webm` | `same_as_input` | No | heavy | `text` (`1–120` chars), `position` (6 presets), `opacity`, `font_size`, `color`; composites RGBA PNG overlay rather than `drawtext` |
| `video_merge` | `mp4`, `mov`, `mkv`, `webm` | `mp4` | **Yes (min 2, max `max_media_merge_files` [10])** | heavy | `target_width`, `target_height` (`64–3840`), `crf` (`16–35`); normalizes mixed resolutions/containers/30fps and injects `anullsrc` for mixed silent clips; combined duration `<= max_media_duration_seconds` (`600s`) |
| `video_extract_frames` | `mp4`, `mov`, `mkv`, `webm` | `zip` | No | standard | `interval_seconds` (`0.25–60.0`), `frame_format` (`jpg`/`png`), `quality` (`1–100`), `max_frames` (`1–max_video_extract_frames` [30]); always outputs `.zip` |

#### B. Audio Operations (Category: `audio` | 9 Operations)

| Operation ID | Input(s) | Output | Multi-Input | Resource Tier | Parameters & Key Limitations |
| --- | --- | --- | --- | --- | --- |
| `wav_to_mp3` | `wav` | `mp3` | No | standard | `bitrate_kbps` (`64–320`); filters valid MP3 sample rates |
| `mp3_to_wav` | `mp3` | `wav` | No | standard | `sample_rate` optional (Hz in standard set `8000..96000`) |
| `m4a_to_mp3` | `aac` (incl. `.m4a`) | `mp3` | No | standard | `bitrate_kbps` (`64–320`) |
| `audio_compress` | `mp3`, `aac` | `same_as_input` (`.m4a` preserved on M4A) | No | standard | `quality` (`low`/`medium`/`high`) or `bitrate_kbps` (`32–320`); preserves original if target >= source or output bloats; WAV intentionally excluded |
| `audio_metadata` | `mp3`, `wav`, `aac` | `json` | No | light | Extracts duration, codec, bitrate, sample rate, channels, layout, container, `media_subtype` |
| `audio_trim` | `mp3`, `wav`, `aac` | `same_as_input` | No | standard | `start_time`, plus strictly one of `end_time` or `duration` (`>= 0.05s`) |
| `audio_merge` | `mp3`, `wav`, `aac` | `mp3` \| `wav` | **Yes (min 2, max 10)** | standard | `output_format` (`mp3`/`wav`), `bitrate_kbps` (`64–320`); resamples mixed inputs to 44.1 kHz stereo; total duration `<= 600s` |
| `audio_volume` | `mp3`, `wav`, `aac` | `same_as_input` | No | standard | Requires **exclusively one** of `volume_percent` (`10–400`) or `gain_db` (`-30.0..20.0`) |
| `audio_speed` | `mp3`, `wav`, `aac` | `same_as_input` | No | standard | `speed` (`0.5–2.0`); single-stage FFmpeg `atempo` |

---

## 4. Planned & Architectural Stub Functionality (Not Active)

### 4.1 Planned Registered Operations (`implemented=False`, 5 Specs)

Submitted jobs targeting these IDs are rejected with `422 UNSUPPORTED_CONVERSION`:

| Engine | Operation ID | Category | Input Formats | Planned Output | `availability_status` | Deferred Reason |
| --- | --- | --- | --- | --- | --- | --- |
| `image` | `image_remove_background` | `image` | `jpg`, `png`, `webp` | `png` | `planned` (Pro) | Requires neural alpha-matting/segmentation models outside current non-AI scope |
| `image` | `image_upscale` | `image` | `jpg`, `png`, `webp` | `png` | `planned` (Pro) | Requires super-resolution models; conventional interpolation already exists as `image_resize` |
| `ai` | `ai_summarize_document` | `document` | `pdf`, `docx`, `txt` | `txt` | `planned` (Pro) | Postponed for dedicated AI Engine & provider/consent rollout |
| `ai` | `ai_ocr_enhance` | `document` | `pdf`, `png`, `jpg` | `pdf` | `planned` (Pro) | Postponed pending OCR / VLM architecture decision |
| `ai` | `ai_natural_language_command` | `document` | `pdf`, `docx`, `xlsx`, `csv` | `txt` | `planned` (Pro) | Postponed for AI orchestration phase |

### 4.2 Architectural Adapters & Providers (Stubbed / Disabled)

- `S3StorageBackend` (`app/storage/s3.py`): Contract stub for AWS S3 / Cloudflare R2 (`STORAGE_BACKEND=s3`); raises `StorageAppError` (`500`).
- `RedisQueueDispatcher` (`app/workers/dispatcher.py`): Contract stub (`QUEUE_BACKEND=redis`); raises `QUEUE_BACKEND_UNAVAILABLE` (`503`).
- `GoogleGeminiProvider`, `MistralProvider`, `GrokProvider` (`app/engines/ai/base.py`): Unconfigured consent-checked stubs returning `is_configured() == False` and raising `UnsupportedConversionError`.
- `InMemoryRateLimiter` (`app/core/security.py`): Single-process sliding window designed for later Redis replacement.
