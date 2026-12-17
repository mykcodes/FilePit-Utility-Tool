# Backend Remediation Report

**Phase:** Backend Correctness & Security Remediation  
**Date:** 2026-12-16  
**Baseline Audited:** Feature Freeze Inventory (`docs/FEATURE_INVENTORY.md`, `docs/OPERATION_COMPATIBILITY_MATRIX.md`, `docs/BACKEND_GAPS.md`)  
**Scope:** Backend correctness fixes, security hardening, regression/security tests, and documentation alignment (`frontend/` untouched, no new utility operations introduced, `79` active + `5` planned operations preserved).

---

## 1. Problems Discovered

### Task 1 — Backend Correctness & Consistency Defects
1. **Encrypted ZIP Upload vs `zip_inspect` Conflict**: `GeneralUtilityOperations.zip_inspect` (`app/engines/documents/utilities.py`) allowed inspecting encrypted ZIP headers (`allow_encrypted=True`), while `FileDetectionService._identify_zip_container` and `_inspect_zip` (`app/services/file_detection.py`) called `validate_zip_archive_safety()` with `allow_encrypted=False`. Encrypted `.zip` uploads were therefore rejected with `400 INVALID_FILE` at `POST /api/v1/uploads` and could never reach `zip_inspect`.
2. **Dependency Registry & Health Mismatches**:
   - `ImageProcessingEngine.check_dependencies()` (`app/engines/images/engine.py`) did not report `"pymupdf"`, even though `image_to_pdf` (`app/engines/images/operations.py`) imports `pymupdf` and declares `required_dependencies=("pillow", "pymupdf")`.
   - `ImageProcessingEngine.check_dependencies()` reported `pillow-heif` as required only for `heic_to_jpg` and `heic_to_png`, while 10 shared operations (`image_resize`, `image_crop`, `image_rotate`, `image_flip`, `image_metadata`, `image_strip_exif`, `image_to_pdf`, `image_watermark`, `image_filter`, `images_to_gif`) accepted `"heic"` inputs and failed without `pillow-heif`.
3. **Boolean-to-Numeric Parameter Coercion in Document Engine**: Unlike `ImageProcessingEngine` and `MediaProcessingEngine`, `DocumentProcessingEngine.validate_parameters()` (`app/engines/documents/engine.py`) used plain `int(...)`/`float(...)` and loose `bool(...)` parsing, allowing `True`/`False` to pass numeric checks (e.g. `start_number=True` becoming `1`).
4. **Missing Multi-Input Arity Metadata in Capabilities**: `CapabilityItem` (`app/schemas/capability.py`) and `OperationSpec` (`app/engines/base.py`) exposed `supports_multiple_inputs: bool` without explicit `min_inputs` and `max_inputs` limits.
5. **Documentation & API Error-Code Discrepancies**:
   - `docs/API.md` omitted `400 UNSUPPORTED_FORMAT`, `500 INTERNAL_ERROR`, and `503 QUEUE_BACKEND_UNAVAILABLE` from the documented Error Codes table.
   - `README.md` Known Limitations inaccurately described `.bmp`/`.gif` uploads alongside `.svg` as rejected with `is_supported: false`, whereas `.bmp`/`.gif` are stored with `is_supported: false` and `.svg` is rejected at upload (`400 UNSUPPORTED_FORMAT`).
6. **Overlapping `pypdf` Page-Manipulation Code & Handle Hygiene**: `pdf_merge`, `pdf_split`, `pdf_extract_pages`, and `pdf_reorder_pages` in `app/engines/documents/pdf.py` opened `PdfReader(str(path))` without explicit binary context managers (risking lingering OS file locks on Windows) and duplicated reader/writer boilerplate, while `txt_to_pdf` and `html_to_pdf` duplicated text-decoding loops.

### Task 2 — Security Findings
1. **Plaintext Queued Sensitive Job Parameters**: `pdf_encrypt` (`user_password`, `owner_password`) and `pdf_decrypt` (`password`) stored plaintext credentials in `processing_jobs.parameters_json` while `QUEUED` until worker claim (`scrub_sensitive_parameters`). Also, post-claim retries on failed credential jobs could fail ambiguously using scrubbed `"***"` sentinels.
2. **Rate Limiter Memory Growth & Session-Token Rotation Bypass**:
   - `InMemoryRateLimiter` (`app/core/security.py`) used an unbounded `defaultdict(deque)` that never pruned idle/expired keys.
   - `RequestContextMiddleware` (`app/core/middleware.py`) keyed global traffic by `global:{client_ip}:{session_hint}` (allowing header rotation evasion), and `enforce_route_rate_limit` (`app/dependencies.py`) keyed route limits by `{bucket}:{client_ip}:{identity}` (allowing anonymous `/uploads` calls without `X-Session-Token` to mint new sessions and bypass per-minute upload/job caps).
3. **Absent Pre-Ingestion Malware Screening Hook**: `UploadService.ingest_upload()` (`app/services/upload_service.py`) passed incoming bytes directly to format parsers (`FileDetectionService.detect`) without an intermediate malware screening adapter hook.
4. **Worker-Level Ownership & Workspace Containment Gaps**: `JobExecutionRunner.execute_claimed_job()` (`app/workers/worker.py`) relied solely on enqueue-time checks in `JobService` without re-verifying `session_id` ownership across `primary_file` and `additional_file_ids_json`, or validating `ensure_within_directory(workdir, result.output_path)` prior to persisting output artifacts.

---

## 2. Files Modified & Created

### New Implementation & Test Files
- `backend/app/core/secrets.py` — AES-256-GCM + HKDF-SHA256 parameter protection (`protect_sensitive_parameters`, `unprotect_sensitive_parameters`, `has_scrubbed_sensitive_parameters`).
- `backend/app/services/malware_scanner.py` — `BaseMalwareScanner`, `NoOpMalwareScanner`, `ClamAVDaemonScanner` (TCP `zINSTREAM\0`), `CommandMalwareScanner` (`shell=False`), and `create_malware_scanner`.
- `backend/tests/security/test_remediation_security_and_correctness.py` — 9 regression and security tests covering every fix in Tasks 1 and 2.
- `docs/BACKEND_REMEDIATION_REPORT.md` — This report.
- `docs/SECURITY_REVIEW.md` — Detailed security review report.

### Modified Backend Source Files
- `backend/app/config.py` — Added `job_secret_encryption_key`, `malware_scanner_backend`, `clamav_host`, `clamav_port`, `malware_scanner_command`, `malware_scan_timeout_seconds`, `malware_scan_fail_closed`, and shared local `.dev_session_secret` coordination for `app_env="development"`.
- `backend/app/core/constants.py` — Added `ErrorCode.MALWARE_DETECTED` and `ErrorCode.MALWARE_SCANNER_UNAVAILABLE`.
- `backend/app/core/security.py` — Bounded `InMemoryRateLimiter` (`max_buckets=10_000`, `sweep_interval=256`) with periodic expiry pruning and soonest-expiry eviction.
- `backend/app/core/middleware.py` — Removed untrusted `X-Session-Token` `session_hint` from global rate-limit key (`global:{client_ip}`).
- `backend/app/dependencies.py` — Wired `malware_scanner` into `AppContainer` and `UploadService`; updated `enforce_route_rate_limit` to enforce per-IP and per-session buckets.
- `backend/app/schemas/capability.py` — Added `conditional_dependencies`, `min_inputs`, `max_inputs` to `CapabilityItem`.
- `backend/app/schemas/job.py` — Bounded `CreateJobRequest.additional_file_ids` (`max_length=50`).
- `backend/app/engines/base.py` — Added `min_inputs`, `max_inputs`, `conditional_dependencies` to `OperationSpec`; shared `_parse_int`, `_parse_float`, `_parse_bool` on `BaseProcessingEngine`.
- `backend/app/engines/registry.py` — Updated `resolve_operation(..., input_format=...)` and `resolve_for_format()` to evaluate `conditional_dependencies`.
- `backend/app/engines/documents/pdf.py` — Standardized `pdf_merge`, `pdf_split`, `pdf_extract_pages`, and `pdf_reorder_pages` around deterministic binary context handles and shared helpers (`_open_decrypted_pypdf_reader`, `_write_selected_pages`, `_run_pypdf_page_selection`, `_decode_text_file`) with `ensure_within_directory()` output checks.
- `backend/app/engines/documents/engine.py` — Added `min_inputs`/`max_inputs` on `pdf_merge` and `files_to_zip`; replaced inline `int`/`float`/`bool` conversions in `validate_parameters()` with strict inherited `_parse_*` helpers.
- `backend/app/engines/images/engine.py` — Added `"pymupdf"` dependency check (`required_for=["image_to_pdf"]`), `conditional_dependencies={"heic": ("pillow-heif",)}` across the 10 shared `image_*` operations accepting `"heic"`, `min_inputs=2, max_inputs=50` on `images_to_gif`, and removed duplicate `_parse_*` methods.
- `backend/app/engines/media/engine.py` — Added `min_inputs=2, max_inputs=self._settings.max_media_merge_files` on `video_merge` and `audio_merge`, and removed duplicate `_parse_*` methods.
- `backend/app/services/capability_service.py` — Populated `min_inputs`, `max_inputs`, and `conditional_dependencies` in `to_schema()`.
- `backend/app/services/file_detection.py` — Allowed encrypted standard `.zip` archives through `_identify_zip_container` and `_inspect_zip` (preserving `ZipSlip`/`ZipBomb` checks and reporting `has_encrypted_entries`/`encrypted_entry_count`) while keeping encrypted OOXML containers (`word/`, `ppt/`, `xl/`) rejected.
- `backend/app/services/upload_service.py` — Integrated `self._malware_scanner.scan_file(temp_path)` right after streaming bytes and before `FileDetectionService.detect()`.
- `backend/app/services/job_service.py` — Evaluated `resolve_operation(..., input_format=...)`, encrypted queued sensitive parameters with `protect_sensitive_parameters()`, and blocked retries when credentials were already scrubbed to `"***"`.
- `backend/app/workers/worker.py` — Re-verified `primary_file.session_id == job.session_id` and additional file ownership on claim, decrypted `parameters` in memory (`unprotect_sensitive_parameters`) in `try/finally` before `scrub_sensitive_parameters()`, and enforced `ensure_within_directory()` on materialized inputs and `result.output_path`.
- `backend/requirements.txt`, `backend/.env.example`, `scripts/check_dependencies.py`, `scripts/setup.py` — Added `cryptography>=42.0.0`, documented new env settings, added `"cryptography"` module verification, and generated local dev keys cleanly in `setup.py`.
- `docs/API.md`, `README.md`, `docs/SECURITY.md`, `docs/ARCHITECTURE.md`, `docs/DEVELOPMENT.md` — Updated error codes, format/limitation behavior, capability fields, security architecture, and dev notes.

---

## 3. Changes Implemented & Verification Summary

- **Capability & Dependency Accuracy**: `create_default_registry(Settings(app_env='test')).list_all_capabilities()` confirmed **84 total operations** (**79 `available`**, **0 `unavailable`**, **5 `planned`**) and `12` OpenAPI schema paths with zero regressions. Mocking `HEIF_AVAILABLE = False` now marks all HEIC-capable operations (`heic_to_*` plus all 10 shared `image_*` ops) as `unavailable` for HEIC files while keeping PNG/JPG/WebP/TIFF operations `available`.
- **Dependency Check (`scripts/check_dependencies.py`)**: All 16 listed Python modules (`fastapi`, `uvicorn`, `pydantic`, `cryptography`, `sqlalchemy`, `alembic`, `pymupdf`, `pypdf`, `pdf2docx`, `docx`, `pptx`, `openpyxl`, `PIL`, `pillow_heif`, `segno`, `pytest`) report `[OK]`. Engine dependencies `ffmpeg`, `libreoffice`, `openpyxl`, `pdf2docx`, `pillow`, `pillow-heif`, `pymupdf`, `pypdf`, `python-docx`, `python-pptx`, and `segno` report `[OK     ]`; `ai_provider` reports `[MISSING]` intentionally as planned/deferred.
- **Automated Test Results (`pytest backend\tests -v -rs`)**:
  - **63 passed, 0 failed, 0 skipped** (`113.55s`), comprising **54** existing unit/integration/security tests plus **9** new remediation and security tests (`backend/tests/security/test_remediation_security_and_correctness.py`).
- **Workspace Hygiene & Constraints**: `storage/tmp/` verified empty; `frontend/` (`app.js`, `index.html`, `styles.css`) remained untouched.

---

## 4. Remaining Risks & Recommendations

1. **Single-Instance Local Infrastructure**: `InMemoryRateLimiter` (`core/security.py`), `DatabaseQueueDispatcher` (SQLite/WAL default), and `LocalStorageBackend` (`storage/local.py`) remain single-node implementations (`S3StorageBackend` and `RedisQueueDispatcher` are still architectural stubs). Multi-replica deployment requires Redis queue/rate-limit adapters and PostgreSQL + S3/R2 storage migration.
2. **Pre-Ingestion Malware Scanner Disabled by Default**: `MALWARE_SCANNER_BACKEND` defaults to `"disabled"` so local development runs without external daemons; public deployments must enable `"clamav"` (with `MALWARE_SCAN_FAIL_CLOSED=true`) or `"command"` against a maintained antivirus engine.
3. **Direct Client IP Extraction**: Rate limiters use `request.client.host`. Behind a reverse proxy/CDN in production, trusted proxy forwarding (`ProxyHeadersMiddleware` / Cloudflare header validation from trusted proxy CIDRs only) must be configured so clients share not a single proxy bucket nor spoof `X-Forwarded-For`.
4. **Anonymous Sessions & Quotas**: Guest sessions (`X-Session-Token`) remain anonymous without per-user accounts, OAuth2/JWT verification, or billing tier (`PremiumTier`) enforcement.
5. **Recommended Next Milestone**: After product UX/API review, either proceed to **Production Infrastructure Migration** (PostgreSQL + Alembic, S3/R2 storage adapter, Redis queue + rate limiter, ClamAV sidecar, reverse-proxy TLS/IP trust, unprivileged container workers) or finalize the frontend integration against the stabilized 79-operation backend contract.
