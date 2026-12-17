# Backend Audit: Overlaps, Inconsistencies, Discrepancies & Priority Gaps

**Audit Date:** 2026-12-16  
**Status:** Feature Freeze Audit Report (Read-Only Assessment — Zero Code Changes Made)

---

## 1. Duplicate or Overlapping Operations

1. **Three Overlapping PDF Page-Subsetting Operations (`pdf_extract_pages` vs `pdf_reorder_pages` vs `pdf_split`)**
   - All three live in `app/engines/documents/pdf.py`, accept `pdf`, and use `pypdf` (`PdfReader`/`PdfWriter`).
   - `pdf_extract_pages` (`page_ranges="1, 3-5"`) and `pdf_reorder_pages` (`page_order="3, 1-2"` / `"5-1"`) produce nearly identical output PDFs for forward non-duplicate selections; they differ only in that `pdf_reorder_pages` permits inverted ranges (`5-1`) and duplicates, whereas `pdf_extract_pages` deduplicates via `expand_ranges_to_page_indices`.
   - `pdf_split` with a single range (e.g., `"1-2"`) behaves identically to `pdf_extract_pages` (emitting one single-PDF file, `archived=False`), only diverging when given multiple comma-separated ranges (`zip`).
   - *Recommendation (post-freeze)*: Consider merging `pdf_reorder_pages` into `pdf_extract_pages` (or keeping distinct UI labels cleanly documented while unifying internal range parsing).

2. **`video_compress` Scaling vs `video_resize`** (`app/engines/media/operations.py`)
   - `video_compress` already supports `max_width` and `max_height` downscaling plus CRF/bitrate adjustment; `video_resize` performs aspect-ratio-preserving or fixed `width`x`height` Lanczos scaling + optional `crf`.
   - *Distinction*: `video_compress` enforces a no-bloat fallback and never upscales or breaks aspect ratio, whereas `video_resize` allows exact target sizing (including non-proportional scaling and upscaling within `max_media_dimension`). Acceptable, though overlapping cleanly in filter pipelines.

3. **`video_thumbnail` vs `video_extract_frames`** (`app/engines/media/operations.py`)
   - Both extract decoded PNG/JPG frames from video via FFmpeg (`mjpeg`/`png` `image2`), differing by single timestamp vs periodic sampling into `.zip`. Clean functional split, though parameter names differ (`output_format` on `video_thumbnail` vs `frame_format` on `video_extract_frames`).

4. **Upload-Time Inspection Metadata vs Explicit `*_metadata` & `zip_inspect` Operations**
   - `FileDetectionService` already populates `StoredFile.metadata_json` at `POST /api/v1/uploads` (`page_count`, `sheet_names`, `slide_count`, image EXIF orientation/dimensions, FFprobe media summary, ZIP entries preview).
   - Separate operations (`pdf_metadata`, `docx_metadata`, `pptx_metadata`, `xlsx_metadata`, `image_metadata`, `video_metadata`, `audio_metadata`, `zip_inspect`) run again to produce downloadable `.json` reports with deeper details (per-sheet `max_row`/`max_column`, full EXIF tags, complete stream info, all ZIP entry sizes).

5. **`txt_to_pdf` vs `html_to_pdf` Renderer Duplication**
   - `PdfOperations.txt_to_pdf` escapes text into `<pre>` HTML and calls `_render_html_story_to_pdf`; `html_to_pdf` sanitizes HTML and calls the exact same `_render_html_story_to_pdf`, while duplicating decoding logic (`read_bytes()` loop) instead of sharing one helper.

---

## 2. Incomplete Implementations, Quirks & Code Inconsistencies

1. **Encrypted ZIP Upload vs `zip_inspect` Feature Conflict** *(Real Logic Mismatch)*
   - `GeneralUtilityOperations.zip_inspect` (`app/engines/documents/utilities.py:368`) passes `allow_encrypted=True` to `validate_zip_archive_safety` and records `"encrypted": bool(info.flag_bits & 0x1)` to fulfill its spec (*"List ZIP archive entries... and encryption flags"*).
   - However, `FileDetectionService._identify_zip_container` (`file_detection.py:216`) and `_inspect_zip` (`file_detection.py:557`) call `validate_zip_archive_safety` with the default `allow_encrypted=False`. Consequently, any encrypted ZIP upload is rejected at `POST /uploads` (`400 INVALID_FILE`) and can never reach `zip_inspect`.

2. **Dependency Registry `required_for` Mismatches** *(Registry vs Health Metadata)*
   - `ImageProcessingEngine` declares `required_dependencies=("pillow", "pymupdf")` on `image_to_pdf`, yet `"pymupdf"` is only reported by `DocumentProcessingEngine.check_dependencies()` (`required_for` omits `image_to_pdf`).
   - `ImageProcessingEngine.check_dependencies()` declares `required_for=["heic_to_jpg", "heic_to_png"]` under `"pillow-heif"`, omitting the 10 shared operations (`image_resize`, `image_crop`, `image_rotate`, `image_flip`, `image_metadata`, `image_strip_exif`, `image_to_pdf`, `image_watermark`, `image_filter`, `images_to_gif`) that accept `"heic"` inputs and fail without `pillow-heif`.

3. **`.m4a` vs `aac` Detection Edge Case Without FFmpeg & Storage Naming**
   - When FFprobe is absent on the host, uploading an `.m4a` using generic `isom`/`mp42` major brand falls back to `mp4` in `FileDetectionService._identify_format` (`file_detection.py:189`), failing `FileValidationService` with `400 EXTENSION_MISMATCH` (`'.m4a'` expected `'aac'`) instead of storing `is_supported=False` ("FFmpeg unavailable").
   - When FFmpeg is present, M4A jobs (`audio_trim`, `audio_volume`, `audio_speed`, `audio_compress`) persist `output_format="aac"`, `detected_mime="audio/aac"`, and `storage_key="outputs/<uuid>.aac"` (`worker.py:185`), while `output_filename` ends in `.m4a` and `output_metadata` tags `media_subtype="m4a"`.

4. **Silent Video Capabilities Show `video_mute`**
   - `CapabilityService.get_capabilities_for_file` filters `video_to_mp3` out when `metadata_json["has_audio"] is False` (`capability_service.py:92`), but leaves `video_mute` inside `available_operations` (it executes cleanly as a `-c:v copy -an` no-op with `had_audio_originally=False`, slightly inconsistent with `video_to_mp3`).

5. **Dynamic `output_format` Predictability Before Execution**
   - `pdf_extract_images` advertises `output_format="zip"`, yet yields `"png"` or `"jpg"` if only 1 embedded image exists.
   - `pdf_to_png`, `pdf_to_jpg`, `pdf_split`, `xlsx_to_csv` advertise single-item formats (`png`, `jpg`, `pdf`, `csv`), yet yield `"zip"` on multi-page/multi-range/multi-sheet inputs.
   - Queueing any of these sets `job.output_format` to the spec default before completion, then overwrites it upon completion.

6. **Multi-Input Arity Missing from `CapabilityItem` Schema**
   - `CapabilityItem` exposes `supports_multiple_inputs: bool`, without `min_inputs` or `max_inputs`. API clients cannot dynamically distinguish **mandatory multi-file** ops (`pdf_merge`, `images_to_gif`, `video_merge`, `audio_merge`, min 2) from **optional multi-file** (`files_to_zip`, min 1) or discover per-op caps (`20` vs `50` vs `10`).

7. **Cross-Engine Boolean-Int Parameter Validation Inconsistency**
   - `ImageProcessingEngine._parse_int` and `MediaProcessingEngine._parse_int` explicitly reject booleans (`isinstance(value, bool)`).
   - `DocumentProcessingEngine.validate_parameters` uses plain `int(...)` / `float(...)`, so `{"dpi": true}` or `{"angle": true}` evaluates `int(True) == 1` rather than raising a type error before range checks (and `start_number=True` passes `>= 1` silently).

8. **Engine Organization Quirk**
   - `txt_to_qr` (`category=image`), `files_to_zip` (`category=archive`), and `zip_inspect` (`category=archive`) are registered inside `DocumentProcessingEngine` (`engine="document"`), which creates slight semantic coupling cleanly avoidable if a `utility`/`archive` engine is later split out.

9. **Non-Streaming Reads Inside Otherwise Streaming Architecture**
   - `txt_to_pdf` (`pdf.py:633`) and `html_to_pdf` (`pdf.py:1066`) call `.read_bytes()`, `pdf_merge` opens up to 20 `PdfReader` handles concurrently, and `json_format` / `json_to_csv` / `_inspect_json` load full JSON ASTs via `json.load()`. Mitigated today by `max_upload_size_bytes` (`50 MiB`), but worth streaming or tightening if upload caps rise.

10. **Parameter Naming Inconsistency Across Engines**
    - `video_thumbnail` uses `output_format` while `video_extract_frames` uses `frame_format` (to avoid `JobService._prepare_job_spec` overriding `zip` output format).
    - `pdf_extract_pages` / `pdf_split` use `page_ranges`, while `pdf_reorder_pages` uses `page_order`.

---

## 3. Discrepancies Between Documentation and Implementation

1. **`docs/API.md` Error Codes Table Incomplete**:
   - Under HTTP `400` (`docs/API.md:215`), `UNSUPPORTED_FORMAT` is omitted even though `FileDetectionService` / `FileValidationService` return HTTP `400 UNSUPPORTED_FORMAT` (e.g., direct `.svg` upload, unrecognized binary signatures, AVIF).
   - `QUEUE_BACKEND_UNAVAILABLE` (`503` in `app/workers/dispatcher.py:78`) and `INTERNAL_ERROR` (`500` in `app/core/exceptions.py`) are also absent from the Error Codes table.

2. **`README.md` Known Limitations Inaccuracy for `bmp`/`gif` vs `svg`**:
   - `README.md` states: *"BMP and direct GIF/SVG uploads are rejected (`is_supported: false`)"*.
   - Actual code behavior: **`.bmp` and `.gif` uploads are accepted (`201 Created`) and stored with `is_supported: false`**, whereas **`.svg` uploads are rejected outright (`400 UNSUPPORTED_FORMAT`)** before storage persistence.

---

## 4. High-Priority Gaps for a Commercial Digital Utility Platform

### Priority P0 — Commercial Infrastructure & Security Readiness

1. **Non-Stub Distributed Storage (`S3StorageBackend`) & Queue (`RedisQueueDispatcher`)**:
   - Currently `storage_backend="s3"` and `queue_backend="redis"` are non-functional architectural stubs (`s3.py`, `dispatcher.py`), preventing horizontal API/worker scaling or ephemeral container storage.
2. **Distributed Rate Limiter & Bucket Memory Pruning**:
   - `InMemoryRateLimiter` (`core/security.py:130`) cannot share limits across worker/API processes and never evicts old `client_ip:session_hint` keys (slow memory leak under high churn); `middleware.py` allows rate-limit evasion across anonymous session-token rotation (`global:{ip}:{session_hint}`).
3. **Real User Authentication, Quotas & Billing/Tier Enforcement**:
   - `PremiumTier` (`free`/`pro`/`enterprise`) and `user_id` DB columns exist, but all auth is anonymous `X-Session-Token` guest access with zero tier/quota enforcement, no OAuth/JWT verification, and no user account dashboard.
4. **Queued Sensitive Parameter Encryption at Rest**:
   - `pdf_encrypt`/`pdf_decrypt` passwords remain plaintext JSON in `processing_jobs.parameters_json` while `QUEUED` until worker claim (`scrub_sensitive_parameters` runs on claim). Production deployments need envelope encryption or short-lived token references.
5. **Upload Malware Scanning Hook**:
   - No AV/malware scanning (e.g. ClamAV integration) prior to storage/worker execution.

### Priority P1 — High-Demand End-User Utility Gaps

1. **OCR for Scanned PDFs & Images** (`ai_ocr_enhance` currently planned): Students and professionals regularly upload scanned PDFs; `pdf_to_txt` / `pdf_to_docx` / `pdf_to_html` only work on text-embedded PDFs right now.
2. **AI Background Removal & Super-Resolution** (`image_remove_background`, `image_upscale` planned): Top consumer image utilities; deferred pending lightweight ONNX/external opt-in pipeline evaluation.
3. **Legacy Office & Common Document Format Support (`.doc`, `.ppt`, `.xls`, `.rtf`, `.odt`, `.md`)**:
   - Backend already detects `.doc`, `.ppt`, `.xls`, and `.rtf` accurately (`is_supported=False`) and already requires LibreOffice headless (`soffice`), which natively handles `.doc`/`.ppt`/`.xls`/`.rtf`/`.docx`/`.pptx`/`.xlsx` -> PDF conversion if enabled safely. Markdown -> PDF/HTML is also absent.
4. **ZIP Archive Extraction (`zip_extract`)**:
   - Users can create (`files_to_zip`) and inspect (`zip_inspect`) ZIPs, but cannot extract safe contents cleanly (needs per-session extraction or selective download endpoints).
5. **Additional High-Demand Video/Audio/Image Gaps**:
   - Video container exports from `.mkv`/`.webm` -> `.mp4` (`mkv_to_mp4`, `webm_to_mp4` missing as standalone conversions).
   - Animated GIF processing (`gif` inputs currently `is_supported=False`; no `gif_to_mp4` or GIF compression/resize).
   - Audio-only format breadth (`ogg`, `flac`) and video subtitle/rotate utilities.
   - `image_compress` does not accept `heic` or `tiff` (even though all other shared image utilities do).

### Priority P2 — Developer Experience & Maintainability

1. **Alembic Migration Governance**: Ensure `alembic check` stays aligned as `Base.metadata.create_all()` (`init_database`) currently masks missing incremental migrations during dev/test.
2. **Dedicated Multi-Input Validation Metadata in `CapabilityItem`**: Expose `min_inputs`, `max_inputs`, and `conditional_dependencies` cleanly so frontends (beyond the current minimal static console) can build rich validation UIs automatically without hardcoding operation rules.
3. **Structured Error & Request Audit Completeness**: Document `UNSUPPORTED_FORMAT` under HTTP `400` and `QUEUE_BACKEND_UNAVAILABLE` (`503`), and consider returning HTTP `504` (`Gateway Timeout`) instead of `500` for `ProcessingTimeoutError` in API gateway metrics.
