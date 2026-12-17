"""Unit tests for naming safety, local storage, LibreOffice error handling, and job state machine."""

from __future__ import annotations

import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import pytest

from app.config import Settings
from app.core.constants import JobStatus
from app.core.exceptions import (
    MissingDependencyError,
    ProcessingError,
    ProcessingTimeoutError,
    StorageAppError,
)
from app.core.security import generate_session_token, hash_session_token
from app.database.base import utcnow
from app.database.models.job import ProcessingJob
from app.database.repositories.file_repo import FileRepository
from app.database.repositories.job_repo import JobRepository
from app.database.repositories.session_repo import SessionRepository
from app.database.session import create_db_engine, create_session_factory, init_database
from app.engines.documents.libreoffice import LibreOfficeConverter
from app.storage.local import LocalStorageBackend
from app.utils.naming import (
    build_content_disposition,
    build_output_filename,
    generate_storage_key,
    sanitize_display_filename,
)


def test_filename_sanitization_and_unicode_headers() -> None:
    assert sanitize_display_filename("../../etc/passwd") == "passwd"
    assert sanitize_display_filename(r"C:\Windows\System32\evil.pdf") == "evil.pdf"
    assert sanitize_display_filename("CON.pdf") == "_CON.pdf"
    assert sanitize_display_filename("Résumé 2026 final\x00.docx") == "Résumé 2026 final.docx"

    out_name = build_output_filename("Résumé 2026 final.docx", "pdf")
    assert out_name == "Résumé 2026 final.pdf"

    disp = build_content_disposition(out_name)
    assert "filename*=" in disp
    assert "R%C3%A9sum%C3%A9%202026%20final.pdf" in disp

    key1 = generate_storage_key("uploads", "pdf")
    key2 = generate_storage_key("uploads", "pdf")
    assert key1.startswith("uploads/") and key1.endswith(".pdf")
    assert key1 != key2


def test_local_storage_operations_and_traversal_block(tmp_path: Path) -> None:
    storage = LocalStorageBackend(tmp_path / "store")
    assert storage.health_check() is True

    key = generate_storage_key("uploads", "txt")
    info = storage.put_bytes(b"hello storage", key)
    assert info.size_bytes == 13
    assert storage.exists(key) is True

    with storage.open_read(key) as handle:
        assert handle.read() == b"hello storage"

    with pytest.raises(StorageAppError):
        storage.put_bytes(b"x", "../escape.txt")

    assert storage.delete(key) is True
    assert storage.exists(key) is False


def test_libreoffice_converter_handles_missing_timeout_cancel_and_invalid_pdf(
    tmp_path: Path,
    test_settings: Settings,
    monkeypatch,
) -> None:
    monkeypatch.setattr("app.engines.documents.libreoffice.shutil.which", lambda _cmd: None)
    monkeypatch.setattr("app.engines.documents.libreoffice._COMMON_SOFFICE_LOCATIONS", ())
    monkeypatch.setattr("app.engines.documents.libreoffice._discover_windows_registry_soffice", lambda: None)
    conv_missing = LibreOfficeConverter(test_settings.model_copy(update={"libreoffice_path": None}))

    src = tmp_path / "doc.docx"
    src.write_bytes(b"placeholder")
    with pytest.raises(MissingDependencyError):
        conv_missing.convert_to_pdf(input_path=src, input_extension="docx", workdir=tmp_path / "w1")

    fake_lo = tmp_path / "soffice.exe"
    fake_lo.write_bytes(b"stub")
    conv = LibreOfficeConverter(test_settings.model_copy(update={"libreoffice_path": str(fake_lo)}))

    class _FakeHangingProc:
        returncode = None

        def poll(self):
            return None

        def terminate(self):
            self.returncode = -15

        def kill(self):
            self.returncode = -9

        def wait(self, timeout=None):
            return self.returncode

        def communicate(self, timeout=None):
            raise subprocess.TimeoutExpired(cmd=["soffice"], timeout=timeout or 0.1)

    monkeypatch.setattr("app.engines.documents.libreoffice.subprocess.Popen", lambda *_a, **_kw: _FakeHangingProc())
    with pytest.raises(ProcessingTimeoutError):
        conv.convert_to_pdf(input_path=src, input_extension="docx", workdir=tmp_path / "w2", timeout_seconds=1)

    # Cooperative cancellation terminates process cleanly
    with pytest.raises(ProcessingError, match="cancelled"):
        conv.convert_to_pdf(
            input_path=src,
            input_extension="docx",
            workdir=tmp_path / "w_cancel",
            cancel_check=lambda: True,
        )

    class _FakeFailedProc:
        returncode = 1

        def poll(self):
            return self.returncode

        def terminate(self):
            pass

        def kill(self):
            pass

        def wait(self, timeout=None):
            return 1

        def communicate(self, timeout=None):
            return ("", "convert failed")

    # Non-zero exit or missing output file raises ProcessingError
    monkeypatch.setattr("app.engines.documents.libreoffice.subprocess.Popen", lambda *_a, **_kw: _FakeFailedProc())
    with pytest.raises(ProcessingError):
        conv.convert_to_pdf(input_path=src, input_extension="docx", workdir=tmp_path / "w3")


def test_atomic_job_claiming_and_stale_recovery(test_settings: Settings) -> None:
    engine = create_db_engine(test_settings)
    init_database(engine)
    session_factory = create_session_factory(engine)

    with session_factory() as db:
        token_hash = hash_session_token(generate_session_token(), test_settings.session_secret_key or "k")
        sess = SessionRepository(db).create_session(token_hash, ttl_seconds=3600)
        file_rec = FileRepository(db).create(
            session_id=sess.id,
            role="upload",
            storage_key="uploads/sample.pdf",
            original_filename="sample.pdf",
            declared_mime="application/pdf",
            detected_mime="application/pdf",
            detected_format="pdf",
            detected_extension="pdf",
            file_signature="PDF",
            category="document",
            size_bytes=123,
            sha256_hash="0" * 64,
            metadata_json={"page_count": 1},
            is_supported=True,
            support_note=None,
            retention_seconds=3600,
        )
        job_repo = JobRepository(db)
        job = job_repo.create(
            session_id=sess.id,
            input_file_id=file_rec.id,
            additional_file_ids=[],
            engine_name="document",
            operation="pdf_to_txt",
            output_format="txt",
            parameters={},
            max_attempts=2,
            retention_seconds=3600,
        )
        job_id = job.id

    def _claim(worker_name: str) -> str | None:
        with session_factory() as local_db:
            claimed = JobRepository(local_db).claim_next_queued_job(worker_name)
            return claimed.id if claimed else None

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_claim, ["w1", "w2", "w3", "w4"]))

    claimed_ids = [r for r in results if r is not None]
    assert claimed_ids == [job_id]

    # Simulate worker crash with stale heartbeat -> recovery re-queues (attempt_count 1 < max_attempts 2)
    with session_factory() as db:
        rec = db.get(ProcessingJob, job_id)
        assert rec is not None
        rec.heartbeat_at = utcnow() - timedelta(seconds=1200)
        db.commit()

        requeued, failed = JobRepository(db).recover_stale_jobs(stale_timeout_seconds=60)
        assert requeued == 1 and failed == 0
        db.refresh(rec)
        assert rec.status == JobStatus.QUEUED.value

        # Claim second time -> attempt_count becomes 2 == max_attempts -> stale recovery marks FAILED
        claimed_again = JobRepository(db).claim_next_queued_job("w-recovery")
        assert claimed_again is not None
        claimed_again.heartbeat_at = utcnow() - timedelta(seconds=1200)
        db.commit()

        requeued2, failed2 = JobRepository(db).recover_stale_jobs(stale_timeout_seconds=60)
        assert requeued2 == 0 and failed2 == 1
        db.refresh(claimed_again)
        assert claimed_again.status == JobStatus.FAILED.value
        assert claimed_again.error_code == "WORKER_ERROR"

    engine.dispose()
