# Architecture Guide

## Overview

The Universal Digital Utility Workspace is structured as a **modular monolith** built around strict separation between HTTP transport, security validation, file inspection, capability discovery, processing engines, durable job orchestration, and object storage.

```
[Minimal Frontend / API Clients]
              |
              v
[FastAPI v1 Endpoints + Middleware]  <--->  [SQLite (WAL) / PostgreSQL]
      |                    |                        ^
      v                    v                        |
[Upload & Validation]  [JobService + Dispatcher]    |
      |                                             |
      v                                             |
[StorageBackend (Local / S3 stub)] <---- [Dedicated Worker Process]
                                                    |
                                                    v
                                         [EngineRegistry & Engines]
                                          ├── DocumentProcessingEngine
                                          ├── ImageProcessingEngine
                                          ├── MediaProcessingEngine
                                          └── AIProcessingEngine (planned)
```

## Component Responsibilities

### 1. API Layer (`backend/app/api/v1/`)
- Versioned `/api/v1` endpoints validating request schemas (`schemas/`), authenticating anonymous sessions (`dependencies.py`), enforcing rate limits, and returning consistent `ApiResponse` / `ErrorResponse` JSON envelopes.
- Supports single-job submission (`POST /api/v1/jobs`) and atomic multi-job batch submission (`POST /api/v1/jobs/batch`).

### 2. File Detection & Validation (`backend/app/services/`)
- `UploadService` streams multipart payloads in 64 KiB chunks to an isolated temporary work directory while enforcing `MAX_UPLOAD_SIZE_BYTES`, then runs the configured pre-detection `BaseMalwareScanner` hook (`disabled`, ClamAV TCP `INSTREAM`, or `shell=False` AV CLI) prior to parser execution.
- `FileDetectionService` inspects actual file magic bytes, safe ZIP/OOXML container entries, OLE2 streams, text encodings, structural document/image parsers (`pymupdf`, `python-docx`, `python-pptx`, `openpyxl`, `Pillow`, `pillow-heif`), and FFprobe media containers (`mp4`, `mov`, `mkv`, `webm`, `mp3`, `wav`, `aac`/`m4a`, including audio-only `.m4a` ISO BMFF disambiguation and attached cover-art separation) via deterministic binary handles without trusting filenames or client MIME headers.
- Encrypted PDFs are detected cleanly (`metadata["encrypted"] = True`), marked supported exclusively for `pdf_decrypt`, and blocked from all non-decryption PDF operations until unlocked.
- `FileValidationService` rejects executables, oversized uploads, extension mismatches, MIME mismatches, and corrupted files before storage persistence.

### 3. Centralized Capability Registry (`backend/app/engines/registry.py`)
- Engines register `OperationSpec` declarations specifying accepted input formats, output formats, parameter metadata, `min_inputs`/`max_inputs` constraints, required system/library dependencies, format-conditional dependencies (`conditional_dependencies`), resource tier, and caveats.
- `CapabilityService` resolves live availability (`available`, `unavailable`, `planned`) dynamically at request time based on detected file format, encryption state, file support status, format-conditional dependencies, and runtime dependency health checks.

### 4. Processing Engines (`backend/app/engines/`)
- **`DocumentProcessingEngine` (`engines/documents/`)**:
  - `LibreOfficeConverter`: locates `soffice` (`LIBREOFFICE_PATH`, `PATH`, standard Windows/Linux/macOS directories, Windows Registry), isolates deep Windows workdirs into short `%TEMP%\lo_*` directories to avoid Windows `MAX_PATH` (`0xC0000409`) profile crashes, launches headless `subprocess.Popen(..., shell=False, stdin=subprocess.DEVNULL)` with per-job `-env:UserInstallation` profiles, enforces `PROCESSING_TIMEOUT_SECONDS`, monitors `cancel_check()` to terminate cancelled conversions, validates output PDFs, and cleans temporary directories in `finally`.
  - `PdfOperations`: `pdf_to_docx`, `pdf_to_txt`, `pdf_to_png`, `pdf_to_jpg`, `pdf_merge`, `pdf_split`, `pdf_extract_pages`, `pdf_reorder_pages`, `pdf_rotate`, `pdf_page_numbers`, `pdf_watermark`, `pdf_extract_images`, `pdf_to_html`, `html_to_pdf` (static sanitized HTML via `pymupdf.Story`), `pdf_compress` (`low`/`medium`/`high` profiles), `pdf_encrypt` (`aes256`/`aes128`), `pdf_decrypt`, `pdf_metadata`, and `txt_to_pdf` (`a4`/`letter`, configurable font size and monospace layout).
  - `OfficeDocumentOperations`: `xlsx_to_csv`, streaming O(1)-memory `csv_to_xlsx` (`openpyxl(write_only=True)` + OpenXML `<dimension>` injection), `xlsx_metadata`, `docx_to_txt`, `docx_metadata`, `pptx_to_txt`, and `pptx_metadata`.
  - `GeneralUtilityOperations` (`utilities.py`): streaming `json_format`, `json_to_csv`, `csv_to_json`, `txt_cleanup`, `txt_to_qr` (`segno` PNG/SVG), `files_to_zip`, and `zip_inspect`.
  - `validation.py`: validates every generated output artifact (PDF header/encryption state/pages, DOCX/XLSX structure, image verification, ZIP CRC integrity, UTF-8/HTML/SVG/JSON parsing) before a job can enter `COMPLETED`.
- **`ImageProcessingEngine` (`engines/images/`)**:
  - `ImageOperations` (`operations.py`): Pillow + `pillow-heif` processing for format conversion (`png_to_jpg`, `jpg_to_png`, `webp_to_png`, `webp_to_jpg`, `png_to_webp`, `jpg_to_webp`, `heic_to_jpg`, `heic_to_png`, `tiff_to_png`, `tiff_to_jpg`), compression (`image_compress` with non-bloat size-increase guard), resizing (`image_resize`), editing (`image_crop`, `image_rotate`, `image_flip`), overlays & filters (`image_watermark`, `image_filter`), sequence animation (`images_to_gif`), and utilities (`image_metadata`, `image_strip_exif`, `image_to_pdf`).
  - `validation.py`: enforces `MAX_IMAGE_PIXELS`, `MAX_IMAGE_DIMENSION`, and Pillow structural verification (`img.verify()` + `img.load()`) for PNG, JPG, WebP, HEIC, TIFF, and animated GIF before marking image jobs `COMPLETED`.
  - `image_remove_background` and `image_upscale` remain declared with `implemented=False` (`availability_status: "planned"`).
- **`MediaProcessingEngine` (`engines/media/`)**:
  - `discovery.py`: dynamically locates `ffmpeg` and `ffprobe` (`FFMPEG_PATH`/`FFPROBE_PATH` file or directory, `PATH`, Windows Registry User/System `Path` and `App Paths`, and standard OS install paths) and provides OS-safe process-tree termination (`taskkill /T /F` on Windows, `os.killpg` on POSIX).
  - `probe.py`: path-free FFprobe JSON inspector (`-protocol_whitelist file`, capped stream drain) extracting video/audio stream specs while distinguishing embedded album art (`attached_pic`) from actual video streams.
  - `operations.py`: safe `subprocess.Popen(..., shell=False, stdin=subprocess.DEVNULL)` runner (`-nostdin`, `-protocol_whitelist file`, `-progress pipe:1` progress reporting) implementing `mp4_to_webm`, `mov_to_mp4`, `video_compress`, `video_trim`, `video_to_mp3`, `video_thumbnail`, `video_metadata`, `video_to_gif`, `video_mute`, `video_resize`, `video_watermark` (RGBA PNG overlay), `video_merge`, `video_extract_frames`, `wav_to_mp3`, `mp3_to_wav`, `m4a_to_mp3`, `audio_compress`, `audio_metadata`, `audio_trim`, `audio_merge`, `audio_volume`, and `audio_speed`.
  - `validation.py`: re-probes generated media outputs via `ffprobe` (checking non-zero size, duration > 0, valid codecs, expected container/video/audio streams) and verifies image/GIF/ZIP outputs via `validate_image_output` and `validate_zip_artifact`.
- **Future Engines**: `AIProcessingEngine` (with provider-independent `BaseAIProvider` consent guard).

### 5. Job Execution, Recovery, and Cleanup (`backend/app/workers/`, `backend/app/services/cleanup_service.py`)
- `DatabaseQueueDispatcher` persists `QUEUED` jobs into SQLite/PostgreSQL.
- `WorkerService` polls with a `ThreadPoolExecutor` (`WORKER_CONCURRENCY`) and claims jobs atomically via single-statement `UPDATE ... WHERE id = (SELECT ... LIMIT 1) AND status = 'QUEUED' RETURNING id` on SQLite or `SELECT ... FOR UPDATE SKIP LOCKED` on PostgreSQL.
- `JobExecutionRunner` materializes inputs into an isolated per-job work directory, re-verifies session ownership across primary and additional input files, decrypts queued AES-256-GCM sensitive parameters in worker memory and immediately scrubs `processing_jobs.parameters_json` to `"***"`, maintains a periodic heartbeat thread, forwards progress updates, honors cooperative cancellation, enforces `ensure_within_directory()` containment on workspace outputs, validates outputs, stores outputs under opaque UUID keys with accurate output `category`, and deterministically removes the temporary work directory.
- `RecoveryService` runs on API and worker startup to re-queue stale `PROCESSING` jobs with remaining attempts (or mark `FAILED` when exhausted) and clean orphaned temp directories.
- `CleanupService` purges expired files, marks completed jobs `EXPIRED`, sweeps unreferenced storage objects, and protects files actively referenced by `QUEUED` or `PROCESSING` jobs.

### 6. Storage Abstraction (`backend/app/storage/`)
- `StorageBackend` defines `put_file`, `put_bytes`, `open_read`, `materialize_to_path`, `exists`, `delete`, `list_keys`, isolated workdir helpers, and `health_check`.
- `LocalStorageBackend` persists objects under `uploads/` and `outputs/` using UUID keys and enforces strict path containment (`ensure_within_directory`).
- `S3StorageBackend` defines the contract for future S3 / Cloudflare R2 deployments.

## Future Scaling Strategy

1. **Database**: Switch `DATABASE_URL` to PostgreSQL (`postgresql+psycopg://...`) using the existing Alembic migrations and `FOR UPDATE SKIP LOCKED` job claiming path.
2. **Storage**: Implement `boto3` transport in `S3StorageBackend` and set `STORAGE_BACKEND=s3` for S3 or Cloudflare R2.
3. **Queue & Workers**: Implement `RedisQueueDispatcher` (Celery/RQ) and deploy worker replicas horizontally across separate nodes, with a shared Redis rate limiter replacing `InMemoryRateLimiter`.
4. **Authentication**: Populate `user_id` and `owner_type="user"` on existing session/file/job models while keeping anonymous guest sessions optional.
