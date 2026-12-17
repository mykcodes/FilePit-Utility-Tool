# Security Review Report

**Date:** 2026-12-16  
**Scope:** Backend security posture assessment and targeted critical remediation (`Utility Workspace` modular backend).  
**Environment:** Local development / test suite on Windows (`Python 3.12.13`, `FastAPI`, `SQLAlchemy`, `cryptography==51.0.1`).

---

## 1. Critical Security Weaknesses Reviewed & Remediated

### 1.1 Queued Sensitive PDF Credentials Stored in Plaintext
- **Issue**: `pdf_encrypt` (`user_password`, `owner_password`) and `pdf_decrypt` (`password`) accepted plaintext credentials over `POST /api/v1/jobs` and stored them as plaintext JSON inside `processing_jobs.parameters_json` while jobs waited in `QUEUED` state prior to worker claim (`JobRepository.scrub_sensitive_parameters`). Additionally, separate local `development` API and Worker processes generated different random `session_secret_key` instances whenever `SESSION_SECRET_KEY` was blank.
- **Fix Implemented**:
  - Created `app/core/secrets.py` using standard audited `cryptography` primitives (`AESGCM` + `HKDF(SHA256)` derived from `JOB_SECRET_ENCRYPTION_KEY` or `SESSION_SECRET_KEY`).
  - Added `protect_sensitive_parameters()` in `JobService._prepare_job_spec()` (`app/services/job_service.py`) so sensitive keys are stored strictly as authenticated ciphertext envelopes (`{"__enc__": "aes256gcm_v1", "ct": ...}`) bound via AAD `"{session_id}:{operation}:{key}"`.
  - Updated `JobExecutionRunner.execute_claimed_job()` (`app/workers/worker.py`) to decrypt via `unprotect_sensitive_parameters()` into memory inside a `try/finally` block that unconditionally invokes `job_repo.scrub_sensitive_parameters(...)` immediately on claim.
  - Blocked post-claim retries on credential-scrubbed failed jobs (`409 INVALID_JOB_STATE` via `has_scrubbed_sensitive_parameters()`).
  - Updated `Settings._validate_security_defaults()` (`app/config.py`) so `app_env="development"` coordinates a random 48-byte `.dev_session_secret` file inside gitignored `storage_dir` when `SESSION_SECRET_KEY` is blank (`staging`/`production` still require explicit `SESSION_SECRET_KEY`, and `test` remains isolated per instance).
- **Verification**: Verified via `test_queued_sensitive_parameters_encrypted_at_rest_and_scrubbed`: confirmed raw DB `parameters_json` contains neither password in plaintext while `QUEUED`, cross-session/tampered AAD fails decryption with `ProcessingError`, live encryption job succeeds end-to-end, DB row is scrubbed to `"***"`, post-scrub retry returns `409`, and two independent `development` `Settings` instances share encryption/decryption compatibility.

### 1.2 Unbounded Rate Limiter Memory Growth & Session-Rotation Bypass
- **Issue**:
  - `InMemoryRateLimiter._buckets` (`app/core/security.py`) grew monotonically as new client/session keys arrived and never removed expired idle entries.
  - `RequestContextMiddleware` (`app/core/middleware.py`) included `X-Session-Token` prefix `session_hint` in `global:{client_ip}:{session_hint}`, permitting header-rotation evasion of the global per-IP cap.
  - `enforce_route_rate_limit()` (`app/dependencies.py`) keyed route budgets by `{bucket}:{client_ip}:{identity}`, permitting attackers to mint fresh anonymous sessions by omitting `X-Session-Token` on `POST /api/v1/uploads` to bypass `rate_limit_upload_per_minute` (`30/min`).
- **Fix Implemented**:
  - Bounded `InMemoryRateLimiter` (`max_buckets=10_000`, `sweep_interval=256`) with automatic expired-bucket pruning (`_prune_stale_unlocked`) and soonest-expiry eviction when capacity is reached.
  - Keyed `RequestContextMiddleware` strictly on `global:{client_ip}`.
  - Updated `enforce_route_rate_limit()` to enforce both `{bucket}:ip:{client_ip}` and `{bucket}:sid:{identity}` against `limit`.
- **Verification**: Verified via `test_rate_limiter_bounds_eviction_and_session_rotation_resistance` and existing `test_rate_limiting_and_no_path_leakage`: confirmed bucket count never exceeds `max_buckets`, idle keys prune after expiry, and repeated unauthenticated `/uploads` calls without `X-Session-Token` are rate-limited (`429 RATE_LIMIT_EXCEEDED`).

### 1.3 Pre-Ingestion Malware Screening Hook
- **Issue**: Uploaded untrusted bytes went directly from `UploadService` chunked streaming to heavy document/image/media parsers (`PyMuPDF`, `Pillow`, `python-docx`, `FFprobe`) with no configurable AV/malware screening hook.
- **Fix Implemented**:
  - Created `app/services/malware_scanner.py` supporting `MALWARE_SCANNER_BACKEND`:
    - `"disabled"` (`NoOpMalwareScanner`, default for zero-dependency local dev)
    - `"clamav"` (`ClamAVDaemonScanner` streaming `64 KiB` chunks over TCP `zINSTREAM\0` without shell or full-file RAM buffering)
    - `"command"` (`CommandMalwareScanner` using admin-configured CLI command with `shell=False` and timeout)
  - Supports configurable `MALWARE_SCAN_TIMEOUT_SECONDS` (`30s`) and `MALWARE_SCAN_FAIL_CLOSED` (`true` -> `503 MALWARE_SCANNER_UNAVAILABLE` on daemon/CLI failure).
  - Invoked `self._malware_scanner.scan_file(temp_path)` in `UploadService.ingest_upload()` (`app/services/upload_service.py`) **prior** to `FileDetectionService.detect()` and `storage.put_file()`. Detections reject uploads with `400 MALWARE_DETECTED` and remove staging temp dirs in `finally`.
- **Verification**: Verified via `test_malware_scanner_hooks_block_threats_before_detection` against an ephemeral TCP mock `clamd` speaking `zINSTREAM\0`, fail-closed connection refusal checks, and `CommandMalwareScanner` (`sys.executable` with spaces/special chars in filename via `shell=False`), confirming `FileDetectionService.detect()` is called `0` times and `storage.list_keys()` remains empty on threat detection.

### 1.4 Cross-Session Isolation, Workspace Containment & Container Inspection Controls
- **Issue**: Defense-in-depth checks during worker execution and encrypted ZIP safety boundaries needed strengthening so tampered job rows, excessive `additional_file_ids`, or rogue workspace paths could never access another session's files or host paths.
- **Fix Implemented**:
  - Added worker-side ownership checks in `JobExecutionRunner.execute_claimed_job()` confirming `primary_file.session_id == job.session_id` and every `additional_file_ids` record belongs to `job.session_id` (`FAILED` with `FORBIDDEN` if mismatched).
  - Enforced `ensure_within_directory()` across worker materialized input destinations (`inputs_dir`), worker persisted output path (`result.output_path`), and `PdfOperations` output paths.
  - Bounded `CreateJobRequest.additional_file_ids` (`max_length=50` in `app/schemas/job.py`).
  - Kept encrypted OOXML containers (`word/`, `ppt/`, `xl/`) strictly rejected while enabling encrypted standard `.zip` inspection (`has_encrypted_entries`) with full `ZipSlip`/`ZipBomb` checks still enforced, and confirmed explicit `with path.open("rb")` handles close cleanly across `pypdf` operations.
- **Verification**: Verified via `test_worker_enforces_cross_session_ownership_and_workspace_containment`, `test_encrypted_zip_upload_and_zip_inspect_vs_encrypted_ooxml_and_zipslip`, and `test_standardized_pypdf_operations_release_file_handles`.

---

## 2. Test Coverage & Live Command Verification

All verification ran against the remediated codebase in `backend\.venv\Scripts\python.exe` (`Python 3.12.13`):

- Full suite (`pytest backend\tests -v -rs`): **63 passed, 0 failed, 0 skipped** (`113.55s`), covering:
  - `9` new remediation/security regression tests (`backend/tests/security/test_remediation_security_and_correctness.py`)
  - `7` existing core platform security tests (`backend/tests/security/test_security_controls.py`)
  - `4` existing image & media security tests (`test_image_security_controls.py`, `test_media_security_controls.py`)
  - `20` unit tests across detection, registry, image, media, storage, LibreOffice, and job claiming
  - `23` end-to-end API-to-worker integration tests (including live LibreOffice and FFmpeg conversions)
- Dependency verification (`scripts/check_dependencies.py`): `cryptography` + all 15 existing Python packages `[OK]`; all 11 local binary/library engine dependencies `[OK]`; `ai_provider` intentionally `[MISSING]`.

---

## 3. Residual Security Risks (Not Solved in Local Prototype Scope)

1. **Default Local AV Hook Configuration**: `MALWARE_SCANNER_BACKEND` defaults to `disabled` so local developers are not blocked without ClamAV. Public deployments remain exposed to zero-day/malicious payloads unless `"clamav"` or `"command"` is explicitly configured with live signature updates.
2. **TLS Termination & Reverse Proxy IP Trust**: In-memory rate limiting assumes direct peer IP in `request.client.host`. Production ingress behind NGINX/Cloudflare/ALB requires HTTPS termination (to protect `X-Session-Token` and `pdf_encrypt`/`pdf_decrypt` passwords in transit) and trusted-proxy forwarded IP handling alongside a shared Redis rate limiter (`InMemoryRateLimiter` does not synchronize across multiple API worker processes).
3. **No OS-Level Worker Sandboxing Yet**: LibreOffice (`soffice`), FFmpeg, and document parsers run under the same OS user account as the local worker process. Production deployments should isolate workers inside unprivileged containers/microVMs (`seccomp`/AppArmor, read-only rootfs except per-job scratch, cgroup CPU/RAM caps, egress network isolation).
4. **Anonymous Guest Authentication**: `X-Session-Token` provides per-browser session ownership (`HMAC-SHA256` token hashing), not identity-verified user accounts, RBAC, or per-tier quotas.
5. **Local Ephemeral Disk vs Encrypted Object Storage**: Temporary files in `storage/uploads` and `storage/outputs` rely on host filesystem permissions until `S3StorageBackend` (`STORAGE_BACKEND=s3`) with KMS server-side encryption is implemented.
6. **Note on `ClamAVDaemonScanner` / `CommandMalwareScanner` Testing**: ClamAV wire protocol (`zINSTREAM\0`) was tested against an in-process mock TCP daemon speaking the exact `INSTREAM` length-prefixed framing protocol; an actual live `clamd` service was not installed on the local Windows test host.
