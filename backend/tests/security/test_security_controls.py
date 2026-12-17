"""Security control tests: traversal, spoofing, ownership isolation, limits, and state guards."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.core.constants import JobStatus, SESSION_HEADER_NAME
from app.core.security import validate_zip_archive_safety
from app.core.exceptions import FileRejectedError
from app.database.base import utcnow
from app.database.models.file import StoredFile
from app.main import create_app
from app.workers.worker import JobExecutionRunner
from tests.fixtures.builders import (
    make_docx_bytes,
    make_encrypted_pdf_bytes,
    make_pdf_bytes,
    make_png_bytes,
    make_zip_bomb_like_bytes,
    make_zip_slip_bytes,
)


def _upload(client: TestClient, name: str, data: bytes, mime: str, token: str | None = None):
    headers = {SESSION_HEADER_NAME: token} if token else {}
    return client.post("/api/v1/uploads", files={"file": (name, data, mime)}, headers=headers)


def test_path_traversal_sanitization_and_opaque_storage(client: TestClient) -> None:
    pdf_bytes = make_pdf_bytes(["Traversal test"])
    resp = _upload(
        client,
        "../../../etc/../../evil.pdf",
        pdf_bytes,
        "application/pdf",
    )
    assert resp.status_code == 201
    data = resp.json()["data"]
    assert data["file"]["original_filename"] == "evil.pdf"

    container = client.app.state.container
    with container.session_factory() as db:
        rec = db.get(StoredFile, data["file"]["file_id"])
        assert rec is not None
        assert ".." not in rec.storage_key
        assert rec.storage_key.startswith("uploads/")
        assert "evil" not in rec.storage_key


def test_oversized_upload_rejected(client: TestClient) -> None:
    # test_settings configures max_upload_size_bytes = 5 MiB
    oversized = b"%PDF-1.7\n" + (b"0" * (5 * 1024 * 1024 + 1024))
    resp = _upload(client, "huge.pdf", oversized, "application/pdf")
    assert resp.status_code == 413
    assert resp.json()["error"]["code"] == "FILE_TOO_LARGE"


def test_invalid_mime_extension_mismatch_and_corrupt_files_rejected(client: TestClient) -> None:
    # PNG disguised as .pdf -> EXTENSION_MISMATCH
    r1 = _upload(client, "fake.pdf", make_png_bytes(), "application/pdf")
    assert r1.status_code == 400
    assert r1.json()["error"]["code"] == "EXTENSION_MISMATCH"

    # Valid PNG claiming application/pdf MIME -> MIME_MISMATCH
    r2 = _upload(client, "real.png", make_png_bytes(), "application/pdf")
    assert r2.status_code == 400
    assert r2.json()["error"]["code"] == "MIME_MISMATCH"

    # Corrupted DOCX bytes -> CORRUPTED_FILE (zip header + bad zip)
    r3 = _upload(
        client,
        "broken.docx",
        b"PK\x03\x04corrupted_zip_payload",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    assert r3.status_code == 400
    assert r3.json()["error"]["code"] == "CORRUPTED_FILE"

    # Encrypted PDF exposes only pdf_decrypt and blocks other PDF operations
    r4 = _upload(client, "locked.pdf", make_encrypted_pdf_bytes(), "application/pdf")
    assert r4.status_code == 201
    locked_data = r4.json()["data"]
    assert locked_data["file"]["is_supported"] is True
    assert [op["operation"] for op in locked_data["available_operations"]] == ["pdf_decrypt"]

    job_resp = client.post(
        "/api/v1/jobs",
        json={"input_file_id": locked_data["file"]["file_id"], "operation": "pdf_to_txt"},
        headers={SESSION_HEADER_NAME: locked_data["session_token"]},
    )
    assert job_resp.status_code == 422
    assert job_resp.json()["error"]["code"] == "UNSUPPORTED_CONVERSION"


def test_zip_slip_and_zip_bomb_protection(tmp_path: Path) -> None:
    slip_zip = make_zip_slip_bytes(tmp_path / "slip.zip")
    try:
        validate_zip_archive_safety(
            slip_zip,
            max_entries=100,
            max_uncompressed_bytes=10 * 1024 * 1024,
            max_compression_ratio=100,
        )
        raise AssertionError("Expected zip slip archive to be rejected")
    except FileRejectedError as exc:
        assert exc.code == "ARCHIVE_UNSAFE"

    bomb_zip = make_zip_bomb_like_bytes(tmp_path / "bomb.zip", uncompressed_bytes=4 * 1024 * 1024)
    try:
        validate_zip_archive_safety(
            bomb_zip,
            max_entries=100,
            max_uncompressed_bytes=10 * 1024 * 1024,
            max_compression_ratio=50,
        )
        raise AssertionError("Expected high-ratio archive to be rejected")
    except FileRejectedError as exc:
        assert exc.code == "ARCHIVE_UNSAFE"


def test_cross_session_file_and_job_isolation(client: TestClient, runner: JobExecutionRunner) -> None:
    up_a = _upload(client, "a.pdf", make_pdf_bytes(["Owner A"]), "application/pdf").json()["data"]
    token_a = up_a["session_token"]
    file_a = up_a["file"]["file_id"]

    up_b = _upload(
        client,
        "b.docx",
        make_docx_bytes(["Owner B"]),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ).json()["data"]
    token_b = up_b["session_token"]

    # Missing session token -> 401
    assert client.get(f"/api/v1/files/{file_a}").status_code == 401
    assert client.get(f"/api/v1/downloads/{file_a}").status_code == 401
    assert client.get("/api/v1/jobs").status_code == 401

    # Session B accessing Session A's file -> 403
    assert client.get(f"/api/v1/files/{file_a}", headers={SESSION_HEADER_NAME: token_b}).status_code == 403
    assert client.get(f"/api/v1/files/{file_a}/capabilities", headers={SESSION_HEADER_NAME: token_b}).status_code == 403
    assert client.delete(f"/api/v1/files/{file_a}", headers={SESSION_HEADER_NAME: token_b}).status_code == 403
    assert client.get(f"/api/v1/downloads/{file_a}", headers={SESSION_HEADER_NAME: token_b}).status_code == 403

    # Session B submitting job on Session A's file -> 403
    bad_job = client.post(
        "/api/v1/jobs",
        json={"input_file_id": file_a, "operation": "pdf_to_txt"},
        headers={SESSION_HEADER_NAME: token_b},
    )
    assert bad_job.status_code == 403

    # Session A creates job; Session B cannot inspect, cancel, retry, or download output
    job_a = client.post(
        "/api/v1/jobs",
        json={"input_file_id": file_a, "operation": "pdf_to_txt"},
        headers={SESSION_HEADER_NAME: token_a},
    ).json()["data"]["job_id"]

    assert client.get(f"/api/v1/jobs/{job_a}", headers={SESSION_HEADER_NAME: token_b}).status_code == 403
    assert client.post(f"/api/v1/jobs/{job_a}/cancel", headers={SESSION_HEADER_NAME: token_b}).status_code == 403
    assert client.post(f"/api/v1/jobs/{job_a}/retry", headers={SESSION_HEADER_NAME: token_b}).status_code == 403

    runner.process_next_job("sec-worker")
    done_job = client.get(f"/api/v1/jobs/{job_a}", headers={SESSION_HEADER_NAME: token_a}).json()["data"]
    out_id = done_job["output_file_id"]
    assert client.get(f"/api/v1/downloads/{out_id}", headers={SESSION_HEADER_NAME: token_b}).status_code == 403


def test_invalid_job_transitions_and_expired_download_rejected(
    client: TestClient,
    runner: JobExecutionRunner,
) -> None:
    up = _upload(client, "pages.pdf", make_pdf_bytes(["P1", "P2"]), "application/pdf").json()["data"]
    token = up["session_token"]
    file_id = up["file"]["file_id"]

    # Invalid split page ranges rejected at submission
    bad_split = client.post(
        "/api/v1/jobs",
        json={"input_file_id": file_id, "operation": "pdf_split", "parameters": {"page_ranges": "1-99"}},
        headers={SESSION_HEADER_NAME: token},
    )
    assert bad_split.status_code == 422
    assert bad_split.json()["error"]["code"] == "INVALID_PARAMETERS"

    # Completed job cannot be cancelled or retried
    job_id = client.post(
        "/api/v1/jobs",
        json={"input_file_id": file_id, "operation": "pdf_to_txt"},
        headers={SESSION_HEADER_NAME: token},
    ).json()["data"]["job_id"]

    # Queued job cannot be retried
    retry_queued = client.post(f"/api/v1/jobs/{job_id}/retry", headers={SESSION_HEADER_NAME: token})
    assert retry_queued.status_code == 409

    runner.process_next_job("sec-worker")
    done = client.get(f"/api/v1/jobs/{job_id}", headers={SESSION_HEADER_NAME: token}).json()["data"]
    assert done["status"] == JobStatus.COMPLETED.value
    out_id = done["output_file_id"]

    assert client.post(f"/api/v1/jobs/{job_id}/cancel", headers={SESSION_HEADER_NAME: token}).status_code == 409
    assert client.post(f"/api/v1/jobs/{job_id}/retry", headers={SESSION_HEADER_NAME: token}).status_code == 409

    # Expire output file -> download must return 410 EXPIRED_RESOURCE
    container = client.app.state.container
    with container.session_factory() as db:
        out_rec = db.get(StoredFile, out_id)
        assert out_rec is not None
        out_rec.expires_at = utcnow() - timedelta(minutes=1)
        db.commit()

    exp_dl = client.get(f"/api/v1/downloads/{out_id}", headers={SESSION_HEADER_NAME: token})
    assert exp_dl.status_code == 410
    assert exp_dl.json()["error"]["code"] == "EXPIRED_RESOURCE"


def test_rate_limiting_and_no_path_leakage(tmp_path: Path) -> None:
    limited_settings = Settings(
        app_env="test",
        database_url=f"sqlite:///{(tmp_path / 'rl.db').as_posix()}",
        storage_dir=tmp_path / "rl_storage",
        rate_limit_enabled=True,
        rate_limit_requests_per_minute=5,
        session_secret_key="rate-limit-test-key-32-characters-long",
        log_level="WARNING",
    )
    app = create_app(settings=limited_settings)
    with TestClient(app) as rl_client:
        statuses = [rl_client.get("/api/v1/health").status_code for _ in range(7)]
        assert 200 in statuses
        assert 429 in statuses

        last = rl_client.get("/api/v1/health")
        assert last.status_code == 429
        assert "Retry-After" in last.headers
        body = last.json()
        assert body["success"] is False
        assert body["error"]["code"] == "RATE_LIMIT_EXCEEDED"
        assert str(tmp_path) not in last.text
