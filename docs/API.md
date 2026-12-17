# REST API Reference

Base Path: `/api/v1`  
Interactive Swagger UI: `/docs`  
OpenAPI Schema: `/api/v1/openapi.json`

## Authentication & Sessions

All file, per-file capability, job, and download endpoints enforce ownership via `X-Session-Token`.

- Calling `POST /api/v1/uploads` **without** `X-Session-Token` creates a new anonymous session and returns the token in both:
  - Response header: `X-Session-Token: <token>`
  - Response JSON: `data.session_token`
- Subsequent requests must include `X-Session-Token: <token>`.

## Response Envelopes

**Success:**
```json
{
  "success": true,
  "data": {}
}
```

**Error:**
```json
{
  "success": false,
  "error": {
    "code": "ERROR_CODE",
    "message": "Human-readable explanation.",
    "details": null
  }
}
```

---

## Endpoints

### 1. Health Check
`GET /api/v1/health`

Returns database health, storage health, active worker count, and live dependency availability (`libreoffice`, `pymupdf`, `pypdf`, `pdf2docx`, `python-docx`, `python-pptx`, `openpyxl`, `pillow`, `pillow-heif`, `segno`, `ffmpeg`, `ai_provider`).

### 2. Upload File
`POST /api/v1/uploads` (`multipart/form-data`, field name `file`)

Inspects file signature, validates size/extension/MIME integrity, extracts safe metadata, stores file under a generated UUID key, and returns detected info + available operations.

### 3. List Session Files
`GET /api/v1/files?role=upload|output` *(Header: `X-Session-Token`)*

Returns active, non-expired files owned by the current session.

### 4. Get File Detail
`GET /api/v1/files/{file_id}` *(Header: `X-Session-Token`)*

Returns detected file metadata and dynamically resolved capabilities.

### 5. Delete File
`DELETE /api/v1/files/{file_id}` *(Header: `X-Session-Token`)*

Explicitly deletes an owned file and purges temporary storage. Returns `409 Conflict` if referenced by an active (`QUEUED` or `PROCESSING`) job.

### 6. List Global Capabilities
`GET /api/v1/capabilities`

Returns all registered operations across engines with live `available`, `unavailable`, or `planned` status, parameter descriptors, `min_inputs` / `max_inputs` constraints, `conditional_dependencies` (per-format runtime requirements such as `"heic": ["pillow-heif"]`), and caveats.

### 7. Get File Capabilities
`GET /api/v1/files/{file_id}/capabilities` *(Header: `X-Session-Token`)*

Returns available and unavailable/planned operations tailored to `{file_id}` (evaluating both operation dependencies and format-conditional dependencies).
- Note: Password-protected PDFs return **only** `pdf_decrypt` in `available_operations` and list all other PDF operations under `unavailable_operations` until unlocked. Unencrypted PDFs exclude `pdf_decrypt` from `available_operations`.
- Note: Silent videos without an audio track (`has_audio: false`) automatically exclude `video_to_mp3` from `available_operations`.
- Note: Encrypted standard `.zip` archives are accepted on upload with `has_encrypted_entries: true` metadata so `zip_inspect` can report their contents safely without extracting encrypted payloads (encrypted OOXML `.docx`/`.pptx`/`.xlsx` files are still rejected on upload).

### 8. Create Processing Job
`POST /api/v1/jobs` *(Header: `X-Session-Token`)*

Request body:
```json
{
  "input_file_id": "uuid",
  "additional_file_ids": [],
  "operation": "pdf_extract_pages",
  "parameters": {
    "page_ranges": "3, 1-2"
  }
}
```

Returns `201 Created` with `JobInfo` (`status: "QUEUED"`). Sensitive keys (`password`, `user_password`, `owner_password`) are encrypted at rest with AES-256-GCM while queued, redacted to `"***"` in API responses, and scrubbed from database storage once claimed by the worker.

### 9. Create Batch Processing Jobs
`POST /api/v1/jobs/batch` *(Header: `X-Session-Token`)*

Submits between 1 and 20 jobs atomically (`{"jobs": [CreateJobRequest, ...]}`). Every item is validated for ownership, compatibility, dependencies, and parameters before any job is enqueued. Returns `201 Created` with `{"jobs": [...], "total_created": N}`.

### 10. List Jobs
`GET /api/v1/jobs?status=COMPLETED&limit=50&offset=0` *(Header: `X-Session-Token`)*

Lists jobs belonging to the current session ordered newest-first.

### 11. Get Job Status
`GET /api/v1/jobs/{job_id}` *(Header: `X-Session-Token`)*

Returns status (`QUEUED`, `PROCESSING`, `COMPLETED`, `FAILED`, `CANCELLED`, `EXPIRED`), `progress_percent`, `progress_message`, `output_file_id`, `download_url`, `output_metadata`, and structured errors when failed.

### 12. Cancel Job
`POST /api/v1/jobs/{job_id}/cancel` *(Header: `X-Session-Token`)*

Cancels a `QUEUED` job immediately or flags a `PROCESSING` job for cooperative cancellation (terminating active LibreOffice or FFmpeg process trees when applicable). Returns `409` for terminal states.

### 13. Retry Job
`POST /api/v1/jobs/{job_id}/retry` *(Header: `X-Session-Token`)*

Re-queues an eligible `FAILED` job when `attempt_count < max_attempts` and source files remain valid.

### 14. Download Output
`GET /api/v1/downloads/{file_id}` *(Header: `X-Session-Token`)*

Streams the stored file with canonical MIME type, `X-Content-Type-Options: nosniff`, and RFC 6266 UTF-8 `Content-Disposition`.

---

## Document, Data, QR & Archive Operation Parameters

| Operation | Parameters |
| --- | --- |
| `docx_to_pdf`, `pptx_to_pdf`, `xlsx_to_pdf` | None (requires LibreOffice `soffice`; returns `503 MISSING_DEPENDENCY` if absent on host) |
| `txt_to_pdf` | `page_size`: `"a4"` \| `"letter"` (default `"a4"`); `font_size`: 8–24 (default `11`); `monospace`: bool (default `false`) |
| `html_to_pdf` | `page_size`: `"a4"` \| `"letter"` (default `"a4"`). Sanitizes static HTML before offline rendering. |
| `pdf_to_docx`, `pdf_to_txt`, `pdf_to_html`, `pdf_metadata`, `pdf_extract_images` | None (`pdf_extract_images` returns single image or `.zip`) |
| `pdf_to_png`, `pdf_to_jpg` | `dpi`: 72–300 (default `150`); `page_ranges`: optional 1-based range string |
| `pdf_merge` | `additional_file_ids`: 1+ session-owned PDF IDs (`MAX_MERGE_FILES`) |
| `pdf_split` | `page_ranges`: required 1-based range string (e.g. `"1-2, 4"`) |
| `pdf_extract_pages` | `page_ranges`: required 1-based range string (e.g. `"3, 1-2"`) |
| `pdf_reorder_pages` | `page_order`: required ordered 1-based page expression (e.g. `"4, 2, 1"` or `"5-1"`) |
| `pdf_rotate` | `angle`: required `90` \| `180` \| `270`; `page_ranges`: optional 1-based range string |
| `pdf_page_numbers` | `position`: `"bottom_center"` \| `"bottom_right"` \| `"bottom_left"` \| `"top_center"` \| `"top_right"` \| `"top_left"`; `number_format`: `"n_of_total"` \| `"number"` \| `"page_n_of_total"`; `start_number`: `>= 1` (default `1`); `font_size`: 6–36 (default `10`); `page_ranges`: optional |
| `pdf_watermark` | `text`: required 1–120 chars; `position`: `"diagonal"` \| `"center"` \| `"header"` \| `"footer"`; `opacity`: 0.05–1.0 (default `0.25`); `font_size`: 10–96 (default `42`); `page_ranges`: optional |
| `pdf_compress` | `profile`: `"low"` \| `"medium"` \| `"high"` (default `"medium"`) |
| `pdf_encrypt` | `user_password`: required (1–128 chars); `owner_password`: optional; `encryption_level`: `"aes256"` \| `"aes128"` |
| `pdf_decrypt` | `password`: required (1–128 chars; valid only on encrypted PDFs) |
| `xlsx_to_csv` | `sheet_name`: optional exact worksheet name |
| `csv_to_xlsx` | `sheet_name`: optional (default `"Sheet1"`); `delimiter`: `""`, `","`, `";"`, `"\\t"`, `"\|"` |
| `xlsx_metadata`, `docx_to_txt`, `docx_metadata`, `pptx_to_txt`, `pptx_metadata` | None |
| `json_format` | `mode`: `"pretty"` \| `"minify"` (default `"pretty"`); `indent`: `2` \| `4` (default `2`); `sort_keys`: bool (default `false`) |
| `json_to_csv` | None (requires non-empty JSON array of objects) |
| `csv_to_json` | `use_header`: bool (default `true`); `delimiter`: `""`, `","`, `";"`, `"\\t"`, `"\|"` |
| `txt_cleanup` | `line_endings`: `"lf"` \| `"crlf"`; `strip_trailing_whitespace`: bool; `remove_empty_lines`: bool; `deduplicate_lines`: bool; `case_transform`: `"none"` \| `"lowercase"` \| `"uppercase"` \| `"title"` |
| `txt_to_qr` | `output_format`: `"png"` \| `"svg"` (default `"png"`); `error_correction`: `"L"` \| `"M"` \| `"Q"` \| `"H"`; `scale`: 2–20 (default `8`); `border`: 1–10 (default `4`) |
| `files_to_zip` | `additional_file_ids`: 0+ compatible session file IDs (up to `MAX_MERGE_FILES`) |
| `zip_inspect` | None |

---

## Image Operation Parameters

| Operation | Parameters |
| --- | --- |
| `png_to_jpg`, `heic_to_jpg`, `webp_to_jpg`, `tiff_to_jpg` | `quality`: 1–100 (default `90`); `background_color`: hex/named RGB color for alpha compositing (default `"#FFFFFF"`) |
| `jpg_to_png`, `webp_to_png`, `heic_to_png`, `tiff_to_png` | None |
| `png_to_webp` | `quality`: 1–100 (default `85`); `lossless`: bool (default `false`) |
| `jpg_to_webp` | `quality`: 1–100 (default `85`) |
| `image_compress` | `quality`: 1–100 (default `80`, JPG/WebP); `optimize`: bool (default `true`); `lossless`: bool (default `false`, WebP). Preserves original bytes if re-encoding inflates size. |
| `image_resize` | `width`, `height`: target px (`>= 1`); `scale_percent`: 1–1000 (mutually exclusive with width/height); `maintain_aspect_ratio`: bool (default `true`); `resampling`: `"lanczos"` \| `"bicubic"` \| `"bilinear"` \| `"nearest"` |
| `image_crop` | `left`, `top`, `right`, `bottom`: required 0-based integers (`0 <= left < right <= display_width`, `0 <= top < bottom <= display_height`) |
| `image_rotate` | `angle`: required clockwise non-zero integer `-359..359`; `background_color`: optional fill for non-90° JPEG corners (default `"#FFFFFF"`) |
| `image_flip` | `direction`: `"horizontal"` \| `"vertical"` (default `"horizontal"`) |
| `image_metadata`, `image_strip_exif` | None |
| `image_to_pdf` | `page_size`: `"fit"` \| `"a4"` \| `"letter"` (default `"fit"`) |
| `image_watermark` | `text`: required 1–120 chars; `position`: `"bottom_right"` \| `"bottom_left"` \| `"top_right"` \| `"top_left"` \| `"center"` \| `"tile"`; `opacity`: 0.05–1.0; `font_size`: 10–200; `color`: RGB hex/name |
| `image_filter` | `preset`: `"none"` \| `"grayscale"` \| `"sepia"` \| `"blur"` \| `"sharpen"` \| `"invert"`; `brightness`: 0.2–3.0; `contrast`: 0.2–3.0; `saturation`: 0.0–3.0; `sharpness`: 0.0–3.0 |
| `images_to_gif` | `additional_file_ids`: 1–49 session image IDs (min 2 total); `frame_duration_ms`: 50–5000 (default `500`); `loop_count`: 0–100 (default `0`); `max_width`: 64–1920 (default `640`) |

*(Note: Format-preserving operations resolve `same_as_input` automatically per uploaded file. `image_remove_background` and `image_upscale` remain `planned` (`implemented=false`).)*

---

## Media Operation Parameters

| Operation | Parameters |
| --- | --- |
| `mp4_to_webm` | `crf`: 15–55 (default `32`); `audio_bitrate_kbps`: 64–`MAX_AUDIO_BITRATE_KBPS` (default `128`) |
| `mov_to_mp4` | `crf`: 16–35 (default `23`); `audio_bitrate_kbps`: 64–`MAX_AUDIO_BITRATE_KBPS` (default `192`) |
| `video_compress` | `profile`: `"low"` \| `"medium"` \| `"high"` (default `"medium"`); `target_bitrate_kbps`: 100–`MAX_VIDEO_BITRATE_KBPS`; `max_width`, `max_height`: 16–`MAX_MEDIA_DIMENSION`; `preserve_audio`: bool (default `true`) |
| `video_trim`, `audio_trim` | `start_time`: seconds or `MM:SS` / `HH:MM:SS` (default `"0"`); `end_time` or `duration` (required, mutually exclusive) |
| `video_to_mp3` | `bitrate_kbps`: 64–320 (default `192`; requires video audio stream) |
| `video_thumbnail` | `timestamp_seconds`: seconds or `MM:SS` / `HH:MM:SS` (default `"0"`, strictly `< duration`); `output_format`: `"jpg"` \| `"png"` (default `"jpg"`); `quality`: 1–100 JPEG quality (default `90`) |
| `video_to_gif` | `start_time`: default `"0"`; `duration`: 0.1–`MAX_GIF_DURATION_SECONDS` (default up to 5s); `fps`: 5–20 (default `10`); `max_width`: 120–800 (default `480`); `loop_count`: 0–100 (default `0`) |
| `video_mute` | None (stream-copies video `-c:v copy -an`) |
| `video_resize` | `width`, `height`: 16–`MAX_MEDIA_DIMENSION` (at least one required; both required when `maintain_aspect_ratio=false`); `maintain_aspect_ratio`: bool (default `true`); `crf`: optional 16–45 |
| `video_watermark` | `text`: required 1–120 chars; `position`: `"bottom_right"` \| `"bottom_left"` \| `"top_right"` \| `"top_left"` \| `"center"` \| `"tile"`; `opacity`: 0.05–1.0; `font_size`: 10–200; `color`: RGB hex/name |
| `video_merge` | `additional_file_ids`: 1–(`MAX_MEDIA_MERGE_FILES - 1`) session video IDs; `target_width`, `target_height`: optional 64–`MAX_MEDIA_DIMENSION`; `crf`: 16–35 (default `23`) |
| `video_extract_frames` | `interval_seconds`: 0.25–60.0 (default `1.0`); `frame_format`: `"jpg"` \| `"png"` (default `"jpg"`); `quality`: 1–100 (default `90`); `max_frames`: 1–`MAX_VIDEO_EXTRACT_FRAMES` (default `10`) |
| `video_metadata`, `audio_metadata` | None |
| `wav_to_mp3`, `m4a_to_mp3` | `bitrate_kbps`: 64–320 (default `192`) |
| `mp3_to_wav` | `sample_rate`: optional Hz in `{8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000, 96000}` |
| `audio_compress` | `quality`: `"low"` \| `"medium"` \| `"high"` (default `"medium"`); `bitrate_kbps`: 32–320 (overrides `quality`). Preserves original bytes if target >= source or output inflates. |
| `audio_merge` | `additional_file_ids`: 1–(`MAX_MEDIA_MERGE_FILES - 1`) audio IDs; `output_format`: `"mp3"` \| `"wav"` (default `"mp3"`); `bitrate_kbps`: 64–320 (default `192`) |
| `audio_volume` | Exactly one of `volume_percent` (10–400) or `gain_db` (-30.0–20.0) |
| `audio_speed` | `speed`: 0.5–2.0 (default `1.25`) |

*(Note: When FFmpeg/FFprobe binaries are unavailable, media capabilities show `unavailable` and jobs return `503 MISSING_DEPENDENCY`.)*

---

## Error Codes

| HTTP Status | Error Code | Meaning |
| --- | --- | --- |
| 400 | `INVALID_FILE` / `EXTENSION_MISMATCH` / `MIME_MISMATCH` / `ARCHIVE_UNSAFE` / `CORRUPTED_FILE` / `UNSUPPORTED_FORMAT` / `MALWARE_DETECTED` | Rejected upload, spoofing, disallowed format (e.g. `.svg`), malware screening hit, or malformed file |
| 401 | `UNAUTHORIZED` | Missing, malformed, or expired session token |
| 403 | `FORBIDDEN` | Resource owned by another session |
| 404 | `FILE_NOT_FOUND` / `JOB_NOT_FOUND` | Missing or deleted resource |
| 409 | `INVALID_JOB_STATE` | Illegal cancel/retry transition, scrubbed-secret retry attempt, or deleting file in active use |
| 410 | `EXPIRED_RESOURCE` | Retention window elapsed |
| 413 | `FILE_TOO_LARGE` | Exceeds `MAX_UPLOAD_SIZE_BYTES`, `MAX_IMAGE_PIXELS`/`MAX_IMAGE_DIMENSION`, `MAX_MEDIA_DURATION_SECONDS`, or `MAX_MEDIA_DIMENSION` |
| 422 | `UNSUPPORTED_CONVERSION` / `INVALID_PARAMETERS` / `VALIDATION_ERROR` | Unsupported format/op or invalid job parameters |
| 429 | `RATE_LIMIT_EXCEEDED` | Per-minute limit reached (`Retry-After` header included) |
| 500 | `PROCESSING_FAILED` / `PROCESSING_TIMEOUT` / `WORKER_ERROR` / `STORAGE_ERROR` / `INTERNAL_ERROR` | Execution, storage, or unhandled server failure |
| 503 | `MISSING_DEPENDENCY` / `QUEUE_BACKEND_UNAVAILABLE` / `MALWARE_SCANNER_UNAVAILABLE` | Required external binary (`soffice`, `ffmpeg`), queue dispatcher backend, or fail-closed malware scanner unavailable |
