"""Regression and security tests for Backend Correctness & Security Remediation."""

from __future__ import annotations

import io
import json
import socket
import struct
import sys
import threading
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.core.constants import ErrorCode, JobStatus, SESSION_HEADER_NAME
from app.core.exceptions import InvalidParametersError, ProcessingError
from app.core.secrets import protect_sensitive_parameters, unprotect_sensitive_parameters
from app.core.security import InMemoryRateLimiter
from app.database.models.job import ProcessingJob
from app.engines.documents.engine import DocumentProcessingEngine
from app.engines.images.engine import ImageProcessingEngine
from app.main import create_app
from app.services.malware_scanner import ClamAVDaemonScanner, CommandMalwareScanner
from app.workers.worker import JobExecutionRunner
from tests.fixtures.builders import (
    make_heic_bytes,
    make_pdf_bytes,
    make_png_bytes,
)


def _build_sample_zip_bytes(entry_name: str = "readme.txt", payload: bytes = b"hello archive") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(entry_name, payload)
    return buf.getvalue()


def _build_encrypted_zip_bytes(entry_name: str = "secret.txt", payload: bytes = b"classified payload") -> bytes:
    """Construct a valid minimal ZIP archive with encryption bit 0x1 set cleanly in headers."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr(entry_name, payload)
    raw = bytearray(buf.getvalue())
    # Set bit 0 (encrypted flag) in local header (offset 6) and central directory header
    cd_offset = raw.index(b"PK\x01\x02")
    raw[6] |= 0x01
    raw[cd_offset + 8] |= 0x01
    return bytes(raw)


def _poll_until_finished(client: TestClient, runner: JobExecutionRunner, token: str, job_id: str) -> dict:
    runner.process_next_job(worker_id="remediation-test-worker")
    resp = client.get(f"/api/v1/jobs/{job_id}", headers={SESSION_HEADER_NAME: token})
    assert resp.status_code == 200
    return resp.json()["data"]


def test_encrypted_zip_upload_and_zip_inspect_vs_encrypted_ooxml_and_zipslip(
    client: TestClient,
    runner: JobExecutionRunner,
) -> None:
    enc_zip = _build_encrypted_zip_bytes("notes/confidential.txt", b"cipher-bytes-here")
    up_resp = client.post(
        "/api/v1/uploads",
        files={"file": ("vault.zip", enc_zip, "application/zip")},
    )
    assert up_resp.status_code == 201
    data = up_resp.json()["data"]
    token = data["session_token"]
    file_info = data["file"]

    assert file_info["detected_format"] == "zip"
    assert file_info["is_supported"] is True
    assert file_info["metadata"]["has_encrypted_entries"] is True
    assert file_info["metadata"]["encrypted_entry_count"] == 1
    assert any(op["operation"] == "zip_inspect" for op in data["available_operations"])

    job_resp = client.post(
        "/api/v1/jobs",
        headers={SESSION_HEADER_NAME: token},
        json={"input_file_id": file_info["file_id"], "operation": "zip_inspect", "parameters": {}},
    )
    assert job_resp.status_code == 201
    job = _poll_until_finished(client, runner, token, job_resp.json()["data"]["job_id"])
    assert job["status"] == JobStatus.COMPLETED.value

    dl = client.get(f"/api/v1/downloads/{job['output_file_id']}", headers={SESSION_HEADER_NAME: token})
    assert dl.status_code == 200
    inspected = json.loads(dl.content.decode("utf-8"))
    assert inspected["entry_count"] == 1
    assert inspected["entries"][0]["filename"] == "notes/confidential.txt"
    assert inspected["entries"][0]["encrypted"] is True

    # Encrypted OOXML documents (word/document.xml with encryption flag) must still be rejected
    enc_ooxml_buf = io.BytesIO()
    with zipfile.ZipFile(enc_ooxml_buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types></Types>")
        zf.writestr("word/document.xml", "<w:document/>")
    ooxml_raw = bytearray(enc_ooxml_buf.getvalue())
    ooxml_cd = ooxml_raw.index(b"PK\x01\x02")
    ooxml_raw[6] |= 0x01
    ooxml_raw[ooxml_cd + 8] |= 0x01
    bad_docx = client.post(
        "/api/v1/uploads",
        headers={SESSION_HEADER_NAME: token},
        files={"file": ("locked.docx", bytes(ooxml_raw), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    )
    assert bad_docx.status_code == 400
    assert bad_docx.json()["error"]["code"] == ErrorCode.INVALID_FILE.value

    # Encrypted ZipSlip archives must still be blocked cleanly
    slip_zip = _build_encrypted_zip_bytes("../../etc/passwd", b"x")
    bad_zip = client.post(
        "/api/v1/uploads",
        headers={SESSION_HEADER_NAME: token},
        files={"file": ("traversal.zip", slip_zip, "application/zip")},
    )
    assert bad_zip.status_code == 400
    assert bad_zip.json()["error"]["code"] == ErrorCode.ARCHIVE_UNSAFE.value


def test_dependency_registry_pymupdf_and_conditional_heic(
    client: TestClient,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    img_deps = ImageProcessingEngine(test_settings).check_dependencies()
    assert "pymupdf" in img_deps
    assert img_deps["pymupdf"].required_for == ["image_to_pdf"]

    health = client.get("/api/v1/health").json()["data"]
    dep_map = {item["name"]: item for item in health["dependencies"]}
    assert "image_to_pdf" in dep_map["pymupdf"]["required_for"]

    # Upload a valid HEIC file while HEIF is available
    heic_bytes = make_heic_bytes()
    up_heic = client.post("/api/v1/uploads", files={"file": ("sample.heic", heic_bytes, "image/heic")})
    assert up_heic.status_code == 201
    token = up_heic.json()["data"]["session_token"]
    heic_id = up_heic.json()["data"]["file"]["file_id"]

    # Also upload PNG to contrast format-conditional dependency resolution
    png_bytes = make_png_bytes()
    up_png = client.post(
        "/api/v1/uploads",
        headers={SESSION_HEADER_NAME: token},
        files={"file": ("sample.png", png_bytes, "image/png")},
    )
    assert up_png.status_code == 201
    png_id = up_png.json()["data"]["file"]["file_id"]

    monkeypatch.setattr("app.engines.images.engine.HEIF_AVAILABLE", False)

    heic_caps = client.get(f"/api/v1/files/{heic_id}/capabilities", headers={SESSION_HEADER_NAME: token}).json()["data"]
    heic_unavail = {op["operation"]: op for op in heic_caps["unavailable_operations"]}
    for expected_op in ("heic_to_jpg", "image_resize", "image_filter", "image_to_pdf"):
        assert expected_op in heic_unavail
        assert "pillow-heif" in heic_unavail[expected_op]["missing_dependencies"]

    png_caps = client.get(f"/api/v1/files/{png_id}/capabilities", headers={SESSION_HEADER_NAME: token}).json()["data"]
    png_avail = {op["operation"] for op in png_caps["available_operations"]}
    assert {"image_resize", "image_filter", "image_to_pdf"}.issubset(png_avail)

    # Enqueuing shared op on HEIC while pillow-heif is missing must fail cleanly with 503
    blocked_job = client.post(
        "/api/v1/jobs",
        headers={SESSION_HEADER_NAME: token},
        json={"input_file_id": heic_id, "operation": "image_resize", "parameters": {"percent": 50}},
    )
    assert blocked_job.status_code == 503
    assert blocked_job.json()["error"]["code"] == ErrorCode.MISSING_DEPENDENCY.value


def test_document_engine_rejects_booleans_for_numeric_parameters(test_settings: Settings) -> None:
    doc_engine = DocumentProcessingEngine(test_settings)
    cases = [
        ("txt_to_pdf", {"font_size": True}),
        ("pdf_to_png", {"dpi": True}),
        ("pdf_rotate", {"angle": True}),
        ("pdf_page_numbers", {"start_number": True}),
        ("pdf_page_numbers", {"font_size": False}),
        ("pdf_watermark", {"text": "DRAFT", "opacity": True}),
        ("pdf_watermark", {"text": "DRAFT", "font_size": True}),
        ("json_format", {"indent": True}),
        ("txt_to_qr", {"scale": True}),
        ("txt_to_qr", {"border": False}),
    ]
    for op, bad_params in cases:
        with pytest.raises(InvalidParametersError):
            doc_engine.validate_parameters(op, bad_params)

    # Booleans inside boolean fields remain accepted and parsed strictly
    parsed = doc_engine.validate_parameters("txt_to_pdf", {"font_size": 12, "monospace": "true"})
    assert parsed == {"page_size": "a4", "font_size": 12, "monospace": True}
    with pytest.raises(InvalidParametersError):
        doc_engine.validate_parameters("txt_to_pdf", {"font_size": 12, "monospace": "maybe"})


def test_capability_multi_input_bounds_and_active_operation_count(client: TestClient) -> None:
    caps = client.get("/api/v1/capabilities").json()["data"]
    ops = {item["operation"]: item for item in caps["capabilities"]}

    assert len(ops) == 84
    active_count = sum(1 for item in ops.values() if item["availability_status"] != "planned")
    planned_count = sum(1 for item in ops.values() if item["availability_status"] == "planned")
    assert active_count == 79
    assert planned_count == 5

    assert ops["pdf_merge"]["min_inputs"] == 2
    assert ops["pdf_merge"]["max_inputs"] >= 20
    assert ops["files_to_zip"]["min_inputs"] == 1
    assert ops["files_to_zip"]["max_inputs"] >= 20
    assert ops["images_to_gif"]["min_inputs"] == 2
    assert ops["images_to_gif"]["max_inputs"] == 50
    assert ops["video_merge"]["min_inputs"] == 2
    assert ops["audio_merge"]["min_inputs"] == 2
    assert ops["pdf_to_txt"]["min_inputs"] == 1
    assert ops["pdf_to_txt"]["max_inputs"] == 1


def test_standardized_pypdf_operations_release_file_handles(test_settings: Settings, tmp_path: Path) -> None:
    doc_engine = DocumentProcessingEngine(test_settings)
    src1 = tmp_path / "source1.pdf"
    src2 = tmp_path / "source2.pdf"
    src1.write_bytes(make_pdf_bytes(["P1", "P2", "P3"]))
    src2.write_bytes(make_pdf_bytes(["P4"]))

    workdir = tmp_path / "work"
    workdir.mkdir()
    doc_engine._pdf_ops.pdf_extract_pages(input_path=src1, workdir=workdir, original_name="source1.pdf", page_ranges="3, 1")
    doc_engine._pdf_ops.pdf_reorder_pages(input_path=src1, workdir=workdir, original_name="source1.pdf", page_order="3, 1, 2")
    doc_engine._pdf_ops.pdf_split(input_path=src1, workdir=workdir, original_name="source1.pdf", page_ranges="1-2, 3")
    doc_engine._pdf_ops.pdf_merge(input_paths=[src1, src2], workdir=workdir, original_name="source1.pdf")

    # On Windows, any unclosed PdfReader binary descriptor raises PermissionError here
    src1.unlink()
    src2.unlink()


def test_queued_sensitive_parameters_encrypted_at_rest_and_scrubbed(
    app_instance,
    client: TestClient,
    runner: JobExecutionRunner,
    tmp_path: Path,
) -> None:
    container = app_instance.state.container
    secret_pw = "UltraSecretPDF!2026"
    owner_pw = "OwnerMaster!2026"

    up_resp = client.post(
        "/api/v1/uploads",
        files={"file": ("contract.pdf", make_pdf_bytes(["Page One"]), "application/pdf")},
    )
    assert up_resp.status_code == 201
    token = up_resp.json()["data"]["session_token"]
    file_id = up_resp.json()["data"]["file"]["file_id"]

    job_resp = client.post(
        "/api/v1/jobs",
        headers={SESSION_HEADER_NAME: token},
        json={
            "input_file_id": file_id,
            "operation": "pdf_encrypt",
            "parameters": {"user_password": secret_pw, "owner_password": owner_pw, "encryption_level": "aes256"},
        },
    )
    assert job_resp.status_code == 201
    job_data = job_resp.json()["data"]
    job_id = job_data["job_id"]
    assert job_data["parameters"]["user_password"] == "***"
    assert job_data["parameters"]["owner_password"] == "***"

    # Inspect queued database row directly: plaintext secrets MUST NOT be persisted while queued
    with container.session_factory() as db:
        row = db.get(ProcessingJob, job_id)
        assert row is not None
        assert row.status == JobStatus.QUEUED.value
        raw_params_str = json.dumps(row.parameters_json)
        assert secret_pw not in raw_params_str
        assert owner_pw not in raw_params_str
        assert row.parameters_json["user_password"]["__enc__"] == "aes256gcm_v1"
        assert row.parameters_json["owner_password"]["__enc__"] == "aes256gcm_v1"

        # Tampering AAD (session/operation/key) must fail integrity verification
        with pytest.raises(ProcessingError):
            unprotect_sensitive_parameters(
                row.parameters_json,
                settings=container.settings,
                session_id="different-session",
                operation=row.operation,
            )

    # Worker claim must decrypt in memory, produce encrypted PDF, and scrub DB to "***"
    completed = _poll_until_finished(client, runner, token, job_id)
    assert completed["status"] == JobStatus.COMPLETED.value

    with container.session_factory() as db:
        after = db.get(ProcessingJob, job_id)
        assert after is not None
        assert after.parameters_json["user_password"] == "***"
        assert after.parameters_json["owner_password"] == "***"
        # Simulate FAILED post-claim job and confirm scrubbed credentials cannot be retried blindly
        after.status = JobStatus.FAILED.value
        db.commit()

    retry_scrubbed = client.post(f"/api/v1/jobs/{job_id}/retry", headers={SESSION_HEADER_NAME: token})
    assert retry_scrubbed.status_code == 409
    assert retry_scrubbed.json()["error"]["code"] == ErrorCode.INVALID_JOB_STATE.value

    # Shared local dev secret file allows separate API & worker processes in development mode
    dev_storage = tmp_path / "shared_dev_storage"
    s_api = Settings(app_env="development", storage_dir=dev_storage)
    s_worker = Settings(app_env="development", storage_dir=dev_storage)
    assert s_api.session_secret_key == s_worker.session_secret_key
    wrapped = protect_sensitive_parameters(
        {"password": "pw1"},
        settings=s_api,
        session_id="sess1",
        operation="pdf_decrypt",
    )
    assert unprotect_sensitive_parameters(
        wrapped,
        settings=s_worker,
        session_id="sess1",
        operation="pdf_decrypt",
    )["password"] == "pw1"


def test_rate_limiter_bounds_eviction_and_session_rotation_resistance(tmp_path: Path) -> None:
    # 1. Capacity cap & stale bucket pruning in InMemoryRateLimiter
    limiter = InMemoryRateLimiter(max_buckets=4, sweep_interval=2)
    for idx in range(25):
        allowed, _ = limiter.check_and_consume(f"flood-ip-{idx}", limit=5, window_seconds=1)
        assert allowed is True
        assert len(limiter._buckets) <= 4

    time.sleep(1.05)
    # Periodic sweep after window elapses prunes expired buckets
    limiter.check_and_consume("fresh-key-1", limit=5, window_seconds=60)
    limiter.check_and_consume("fresh-key-2", limit=5, window_seconds=60)
    assert all(k.startswith("fresh-key-") for k in limiter._buckets)

    # 2. Rotating/omitting X-Session-Token from same IP cannot bypass upload or global limits
    rl_settings = Settings(
        app_env="test",
        database_url=f"sqlite:///{(tmp_path / 'rot_rl.db').as_posix()}",
        storage_dir=tmp_path / "rot_rl_storage",
        rate_limit_enabled=True,
        rate_limit_requests_per_minute=20,
        rate_limit_upload_per_minute=2,
        rate_limit_jobs_per_minute=2,
        session_secret_key="rotation-rate-limit-test-key-32-chars",
        log_level="WARNING",
    )
    rl_app = create_app(settings=rl_settings)
    with TestClient(rl_app) as rl_client:
        csv_bytes = b"name,score\nalice,100\n"
        for _ in range(2):
            r = rl_client.post("/api/v1/uploads", files={"file": ("data.csv", csv_bytes, "text/csv")})
            assert r.status_code == 201
        # Third upload without session token (mints new session) from same IP is STILL rate-limited
        blocked = rl_client.post("/api/v1/uploads", files={"file": ("data.csv", csv_bytes, "text/csv")})
        assert blocked.status_code == 429
        assert blocked.json()["error"]["code"] == ErrorCode.RATE_LIMIT_EXCEEDED.value


def test_malware_scanner_hooks_block_threats_before_detection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Start an ephemeral in-process mock clamd server speaking zINSTREAM\0
    eicar_marker = b"EICAR-STANDARD-ANTIVIRUS-TEST-FILE"
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(5)
    port = server.getsockname()[1]
    stop_flag = threading.Event()

    def _serve_clam() -> None:
        server.settimeout(0.2)
        while not stop_flag.is_set():
            try:
                conn, _ = server.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            with conn:
                header = conn.recv(10)
                if header != b"zINSTREAM\0":
                    continue
                payload = bytearray()
                while True:
                    len_bytes = b""
                    while len(len_bytes) < 4:
                        chunk = conn.recv(4 - len(len_bytes))
                        if not chunk:
                            break
                        len_bytes += chunk
                    if len(len_bytes) < 4:
                        break
                    (chunk_len,) = struct.unpack("!I", len_bytes)
                    if chunk_len == 0:
                        break
                    received = bytearray()
                    while len(received) < chunk_len:
                        part = conn.recv(chunk_len - len(received))
                        if not part:
                            break
                        received.extend(part)
                    payload.extend(received)
                if eicar_marker in payload:
                    conn.sendall(b"stream: Win.Test.EICAR_HDB-1 FOUND\0")
                else:
                    conn.sendall(b"stream: OK\0")

    thread = threading.Thread(target=_serve_clam, daemon=True)
    thread.start()

    try:
        scan_settings = Settings(
            app_env="test",
            database_url=f"sqlite:///{(tmp_path / 'scan.db').as_posix()}",
            storage_dir=tmp_path / "scan_storage",
            malware_scanner_backend="clamav",
            clamav_host="127.0.0.1",
            clamav_port=port,
            malware_scan_fail_closed=True,
            rate_limit_enabled=False,
            session_secret_key="scanner-test-secret-key-at-least-32-chars",
            log_level="WARNING",
        )
        scan_app = create_app(settings=scan_settings)
        detect_calls = {"count": 0}
        orig_detect = scan_app.state.container.detector.detect

        def _spied_detect(*args, **kwargs):
            detect_calls["count"] += 1
            return orig_detect(*args, **kwargs)

        monkeypatch.setattr(scan_app.state.container.detector, "detect", _spied_detect)

        with TestClient(scan_app) as scan_client:
            # Infected upload must fail BEFORE FileDetectionService.detect runs and store nothing
            bad = scan_client.post(
                "/api/v1/uploads",
                files={"file": ("bad.txt", b"hello " + eicar_marker, "text/plain")},
            )
            assert bad.status_code == 400
            assert bad.json()["error"]["code"] == ErrorCode.MALWARE_DETECTED.value
            assert bad.json()["error"]["details"]["threat"] == "Win.Test.EICAR_HDB-1"
            assert detect_calls["count"] == 0
            assert scan_app.state.container.storage.list_keys() == []

            # Clean upload passes ClamAV scan and persists normally
            good = scan_client.post(
                "/api/v1/uploads",
                files={"file": ("good.txt", b"clean text", "text/plain")},
            )
            assert good.status_code == 201
            assert detect_calls["count"] == 1
    finally:
        stop_flag.set()
        server.close()
        thread.join(timeout=2.0)

    # Unreachable scanner with fail_closed=True raises 503 MALWARE_SCANNER_UNAVAILABLE
    closed_scanner = ClamAVDaemonScanner(host="127.0.0.1", port=port, timeout_seconds=1, fail_closed=True)
    probe_file = tmp_path / "probe.txt"
    probe_file.write_bytes(b"abc")
    with pytest.raises(Exception) as exc_info:
        closed_scanner.scan_file(probe_file)
    assert getattr(exc_info.value, "code", None) == ErrorCode.MALWARE_SCANNER_UNAVAILABLE.value

    # CommandMalwareScanner via shell=False executes cleanly on paths with spaces
    spaced_file = tmp_path / "file with spaces & quotes.txt"
    spaced_file.write_bytes(b"payload")
    cmd_clean = CommandMalwareScanner(
        command_template=f'"{sys.executable}" -c "import sys; sys.exit(0)"',
        timeout_seconds=10,
        fail_closed=True,
    )
    assert cmd_clean.scan_file(spaced_file).clean is True

    cmd_threat = CommandMalwareScanner(
        command_template=f'"{sys.executable}" -c "import sys; print(\'TEST_THREAT\'); sys.exit(1)"',
        timeout_seconds=10,
        fail_closed=True,
    )
    threat_res = cmd_threat.scan_file(spaced_file)
    assert threat_res.clean is False
    assert threat_res.threat_name == "TEST_THREAT"


def test_worker_enforces_cross_session_ownership_and_workspace_containment(
    app_instance,
    client: TestClient,
    runner: JobExecutionRunner,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    container = app_instance.state.container

    # Victim uploads File V under Session A; Attacker creates File A under Session B
    up_a = client.post(
        "/api/v1/uploads",
        files={"file": ("victim.zip", _build_sample_zip_bytes(), "application/zip")},
    )
    token_a = up_a.json()["data"]["session_token"]
    file_a = up_a.json()["data"]["file"]["file_id"]

    up_b = client.post(
        "/api/v1/uploads",
        files={"file": ("attacker.txt", b"hello", "text/plain")},
    )
    token_b = up_b.json()["data"]["session_token"]
    file_b = up_b.json()["data"]["file"]["file_id"]

    # Create legitimate job in Session B, then tamper its input_file_id in DB to Session A's file
    job_b_resp = client.post(
        "/api/v1/jobs",
        headers={SESSION_HEADER_NAME: token_b},
        json={"input_file_id": file_b, "operation": "txt_cleanup", "parameters": {}},
    )
    assert job_b_resp.status_code == 201
    job_b_id = job_b_resp.json()["data"]["job_id"]

    with container.session_factory() as db:
        job_row = db.get(ProcessingJob, job_b_id)
        assert job_row is not None
        job_row.input_file_id = file_a
        job_row.operation = "zip_inspect"
        db.commit()

    res = runner.process_next_job("isolation-worker")
    assert res is not None
    assert res.status == JobStatus.FAILED.value
    assert res.error_code == ErrorCode.FORBIDDEN.value
    assert res.output_file_id is None

    # Workspace escape guard: a compromised engine returning output outside workdir is blocked
    job2_resp = client.post(
        "/api/v1/jobs",
        headers={SESSION_HEADER_NAME: token_a},
        json={"input_file_id": file_a, "operation": "zip_inspect", "parameters": {}},
    )
    job2_id = job2_resp.json()["data"]["job_id"]
    outside_file = tmp_path / "outside_secret.txt"
    outside_file.write_text("host-secret", encoding="utf-8")

    _, doc_engine = container.registry.get_operation_entry("zip_inspect")
    from app.engines.base import EngineExecutionOutput

    monkeypatch.setattr(
        doc_engine,
        "execute",
        lambda task: EngineExecutionOutput(
            output_path=outside_file,
            output_format="json",
            output_mime="application/json",
            output_filename="escape.json",
            metadata={},
        ),
    )
    escaped_res = runner.process_next_job("escape-guard-worker")
    assert escaped_res is not None
    assert escaped_res.status == JobStatus.FAILED.value
    assert escaped_res.error_code == ErrorCode.STORAGE_ERROR.value
    assert "outside permitted directory" in (escaped_res.error_message or "")
    assert escaped_res.output_file_id is None
