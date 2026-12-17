# Security Architecture & Hardening Guide

## Threat Model & Untrusted Input Controls

All uploaded files and client-supplied parameters (`filename`, `Content-Type`, job parameters, passwords) are treated as untrusted input.

### Implemented Controls

1. **Streaming Size Enforcement**: `UploadService` streams incoming file chunks into an isolated temporary staging directory and aborts immediately once `MAX_UPLOAD_SIZE_BYTES` is exceeded.
2. **Independent Signature Detection**: `FileDetectionService` validates file magic bytes (`%PDF-`, `PK\x03\x04` OOXML markers, OLE2 streams, image headers, media headers, UTF-8/UTF-16/CP1252 text decoding) independently of client filenames and headers.
3. **Deterministic File Handle Cleanup**: OpenXML and PDF inspection passes explicit `with path.open("rb")` handles so corrupted payloads never leak open OS file locks inside temporary work directories.
4. **Executable Blocking**: PE/MZ (`MZ`), ELF (`\x7fELF`), Mach-O, and unrecognized binary formats are rejected immediately.
5. **Extension & MIME Spoofing Detection**: Discrepancies between file extension, declared `Content-Type`, and inspected file content trigger `EXTENSION_MISMATCH` or `MIME_MISMATCH` rejections.
6. **Image Decompression-Bomb & Dimension Controls**: `FileDetectionService` and `ImageProcessingEngine` enforce `Image.MAX_IMAGE_PIXELS` (`MAX_IMAGE_PIXELS`, default `50,000,000`), `MAX_IMAGE_DIMENSION` (`16,384` px per side), `img.verify()` + `img.load()` structural decoding, EXIF orientation normalization (`exif_transpose`) before cropping/conversion, EXIF binary/MakerNote sanitization in `image_metadata`, full metadata chunk stripping in `image_strip_exif`, and per-operation `PROCESSING_TIMEOUT_SECONDS` limits.
7. **Media Container, Codec, URL-SSRF & Subprocess-Tree Controls**:
    - Upload inspection and `validate_media_output` verify containers via FFprobe (`shell=False`, `-protocol_whitelist file`), rejecting corrupted/truncated containers, zero-stream or zero-duration media, unknown/unsupported codecs, audio uploads containing video tracks, durations above `MAX_MEDIA_DURATION_SECONDS` (`600s`), dimensions above `MAX_MEDIA_DIMENSION` (`3840` px), and excessive video/audio bitrates (`MAX_VIDEO_BITRATE_KBPS`, `MAX_AUDIO_BITRATE_KBPS`).
    - FFmpeg invocations always use argument arrays with `shell=False`, `-nostdin`, `-protocol_whitelist file`, and `ensure_within_directory()` workdir input containment—blocking URLs, remote paths, and shell command injection.
    - Cancellation and `PROCESSING_TIMEOUT_SECONDS` expiration terminate the entire native FFmpeg/FFprobe process tree (`taskkill /PID <pid> /T /F` on Windows; `os.killpg` on POSIX) and unlink partial outputs rather than relying solely on Python thread timeouts.
    - `video_metadata`, `audio_metadata`, and stored file metadata omit internal FFprobe `filename` paths and keep source uploads byte-for-byte immutable.
8. **ZIP / OOXML Decompression Protection**: `validate_zip_archive_safety()` checks archive entry count (`MAX_ARCHIVE_ENTRIES`), total uncompressed bytes (`MAX_ARCHIVE_UNCOMPRESSED_BYTES`), compression ratio (`MAX_COMPRESSION_RATIO`), null bytes, drive prefixes, and `..` traversal paths. Encrypted entries are strictly blocked for OOXML containers (`word/`, `ppt/`, `xl/`), while encrypted standard `.zip` archives are safely permitted for header inspection (`zip_inspect`) without server-side extraction or password guessing.
9. **Filename Sanitization & Opaque Storage**: User filenames are stripped of directory segments, control characters, traversal segments, and Windows reserved device names (`CON`, `PRN`, `AUX`, `NUL`, etc.). Stored objects use generated UUID keys (`uploads/<uuid>.<ext>`, `outputs/<uuid>.<ext>`), never user filenames.
10. **Path Containment**: `LocalStorageBackend` validates every resolved storage key and temporary work directory with `ensure_within_directory()`.
11. **Temporary Directory Isolation**: Every upload inspection and worker job executes inside a dedicated per-task workdir (`storage/tmp/work_<id>_<rand>/`) cleaned up inside `finally`.
12. **Safe LibreOffice Subprocess Invocation**: `LibreOfficeConverter` executes `subprocess.Popen(..., shell=False, stdin=subprocess.DEVNULL)` with explicit argument lists, dedicated per-job `-env:UserInstallation` profile directories (using short isolated `%TEMP%\lo_*` workspaces on deep Windows paths, cleaned in `finally`), cooperative cancellation termination, strict `PROCESSING_TIMEOUT_SECONDS` limits, and sanitized error reporting (never returning host executable or filesystem paths).
13. **Encrypted PDF Isolation & Queued Secret Protection**:
    - Encrypted PDFs expose only `pdf_decrypt` in dynamic capability resolution and block other operations until unlocked.
    - Sensitive job parameters (`password`, `user_password`, `owner_password`) are encrypted at rest while jobs sit in `QUEUED` state (`AES-256-GCM` with `HKDF-SHA256` derived from `JOB_SECRET_ENCRYPTION_KEY` or `SESSION_SECRET_KEY`, authenticated with `session_id:operation:key` AAD via `app/core/secrets.py`), redacted to `"***"` in all API responses (`JobService.to_schema`), decrypted in worker memory upon claim, and immediately scrubbed to `"***"` in `processing_jobs.parameters_json` (`JobRepository.scrub_sensitive_parameters`). Retrying jobs with scrubbed credentials is rejected (`409 INVALID_JOB_STATE`).
14. **Session Ownership, Worker Re-Verification & Token Hashing**: Anonymous session tokens (`secrets.token_urlsafe(32)`) are stored solely as keyed HMAC-SHA256 digests (`hash_session_token`). API endpoints verify ownership (`401`/`403`), and `JobExecutionRunner` re-verifies `primary_file.session_id == job.session_id`, additional input file `session_id` ownership, and `ensure_within_directory(workdir, result.output_path)` workspace containment before materializing or persisting any bytes.
15. **Zero Secret & Path Leakage**: Global exception handlers strip Python tracebacks and filesystem paths from HTTP responses. Document contents and passwords are never logged.
16. **Safe Downloads & Headers**: Downloads enforce `X-Content-Type-Options: nosniff`, `Cache-Control: no-store`, and RFC 6266 UTF-8 `Content-Disposition: attachment`.
17. **HTML Sanitization, SVG Blocking & Safe Watermarks**:
    - `html_to_pdf` strips `<script>`, `<style>` URLs / event attributes, `<iframe>`/`<object>` embeds, and external `http(s)://`/`file://` references before static offline PyMuPDF `Story` rendering (no external SSRF fetches or script execution).
    - Direct `.svg` uploads remain blocked (`UNSUPPORTED_FORMAT`) to avoid hosting/parsing untrusted active XML payloads; controlled `.svg` output is available only as deterministic `segno` QR output validated against `<script` tags.
    - `video_watermark` renders text via Pillow (`render_text_watermark_layer`) into an isolated PNG overlay and composites via FFmpeg `overlay`, preventing `drawtext` filtergraph injection or font-path escaping bugs.
18. **Automatic Data Retention**: `CleanupService` deletes expired uploads and outputs (default 1 hour) while protecting files referenced by active (`QUEUED` or `PROCESSING`) jobs.
19. **Bounded, Rotation-Resistant Rate Limiting**: `InMemoryRateLimiter` caps active tracking buckets (`max_buckets=10,000`) with periodic expiry sweeps and soonest-expiry eviction under flooding. Global middleware rate-limiting keys strictly by client IP (ignoring attacker-controlled `X-Session-Token` prefixes), and route limiters enforce both per-IP and per-session buckets on upload and job endpoints.
20. **Pre-Ingestion Malware Screening Hook**: `UploadService` invokes `BaseMalwareScanner.scan_file()` right after streaming chunks into isolated staging and before file-detection parsers execute (`MALWARE_SCANNER_BACKEND=disabled|clamav|command`, supporting ClamAV TCP `INSTREAM` and `shell=False` AV CLI hooks with `fail_closed` control).
21. **Zero Unconsented External Transmission**: Prototype performs all processing locally and never transmits uploaded files to external AI or third-party APIs.

## Security Assumptions & Production Hardening Checklist

Before exposing this platform to public internet traffic, complete the following hardening steps:

- [ ] Set a high-entropy `SESSION_SECRET_KEY` via secret manager (enforced non-empty in `staging`/`production`).
- [ ] Run behind TLS termination (HTTPS reverse proxy) so passwords sent to `pdf_encrypt`/`pdf_decrypt` and `X-Session-Token` headers are encrypted in transit, and restrict `CORS_ORIGINS` to exact frontend origins.
- [x] Encrypt queued sensitive job parameters at rest (`AES-256-GCM` + `HKDF-SHA256` in `app/core/secrets.py`); configure dedicated `JOB_SECRET_ENCRYPTION_KEY` in production secret management and rotate periodically.
- [ ] Replace `InMemoryRateLimiter` with a Redis-backed distributed rate limiter behind trusted proxy IP extraction.
- [ ] Migrate database from SQLite to PostgreSQL (`DATABASE_URL`) and temporary local disk storage to S3 / Cloudflare R2 (`STORAGE_BACKEND=s3`) with server-side encryption and lifecycle rules.
- [ ] Run worker containers/processes as an unprivileged OS user inside sandboxed containers (seccomp/AppArmor, read-only root filesystem except isolated `/tmp`, memory/CPU cgroup caps, no outbound network access for document conversion workers).
- [ ] Enable `MALWARE_SCANNER_BACKEND=clamav` (with `MALWARE_SCAN_FAIL_CLOSED=true`) or equivalent external AV daemon in production before public untrusted uploads are accepted (integration hook implemented in `app/services/malware_scanner.py`).
- [ ] Replace anonymous guest sessions with full user authentication (OAuth2/OIDC/JWT) mapped to the existing `user_id` columns on sessions, files, and jobs.
