"""End-to-end API + Database + Storage + Worker integration tests."""

from __future__ import annotations

import csv
import io
import json
import zipfile
from datetime import timedelta

import openpyxl
import pymupdf
import pytest
from docx import Document as DocxDocument
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfReader

from app.core.constants import JobStatus, SESSION_HEADER_NAME
from app.database.base import utcnow
from app.database.models.file import StoredFile
from app.database.models.job import ProcessingJob
from app.engines.documents.libreoffice import LibreOfficeConverter
from app.workers.worker import JobExecutionRunner
from tests.fixtures.builders import (
    make_docx_bytes,
    make_pdf_bytes,
    make_pptx_bytes,
    make_xlsx_bytes,
)


def _upload_and_assert(
    client: TestClient,
    *,
    filename: str,
    content: bytes,
    mime: str,
    session_token: str | None = None,
) -> tuple[dict, str]:
    headers = {SESSION_HEADER_NAME: session_token} if session_token else {}
    resp = client.post(
        "/api/v1/uploads",
        files={"file": (filename, content, mime)},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    payload = resp.json()["data"]
    token = session_token or payload["session_token"]
    assert token
    return payload, token


def _run_job_to_completion(
    client: TestClient,
    runner: JobExecutionRunner,
    *,
    token: str,
    input_file_id: str,
    operation: str,
    parameters: dict | None = None,
    additional_file_ids: list[str] | None = None,
) -> tuple[dict, bytes]:
    job_resp = client.post(
        "/api/v1/jobs",
        json={
            "input_file_id": input_file_id,
            "additional_file_ids": additional_file_ids or [],
            "operation": operation,
            "parameters": parameters or {},
        },
        headers={SESSION_HEADER_NAME: token},
    )
    assert job_resp.status_code == 201, job_resp.text
    job_id = job_resp.json()["data"]["job_id"]

    processed = runner.process_next_job("integration-worker")
    assert processed is not None and processed.id == job_id

    status_resp = client.get(f"/api/v1/jobs/{job_id}", headers={SESSION_HEADER_NAME: token})
    assert status_resp.status_code == 200
    job_data = status_resp.json()["data"]
    assert job_data["status"] == JobStatus.COMPLETED.value, job_data
    assert job_data["output_file_id"]

    dl_resp = client.get(job_data["download_url"], headers={SESSION_HEADER_NAME: token})
    assert dl_resp.status_code == 200, dl_resp.text
    return job_data, dl_resp.content


def test_health_and_openapi_docs(client: TestClient) -> None:
    health = client.get("/api/v1/health")
    assert health.status_code == 200
    data = health.json()["data"]
    assert data["status"] == "healthy"
    assert data["database_connected"] is True
    assert data["storage_healthy"] is True
    assert any(dep["name"] == "libreoffice" for dep in data["dependencies"])

    openapi = client.get("/api/v1/openapi.json")
    assert openapi.status_code == 200
    assert "/api/v1/uploads" in openapi.json()["paths"]

    docs = client.get("/docs")
    assert docs.status_code == 200


def test_docx_to_txt_and_metadata_end_to_end(client: TestClient, runner: JobExecutionRunner) -> None:
    docx_bytes = make_docx_bytes(
        ["First heading line", "Second paragraph with Unicode: café résumé"],
        table_rows=[["Header A", "Header B"], ["Row1A", "Row1B"]],
        title="Engineering Spec",
    )
    up_data, token = _upload_and_assert(
        client,
        filename="Engineering Spec.docx",
        content=docx_bytes,
        mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    file_id = up_data["file"]["file_id"]
    avail_ops = {op["operation"] for op in up_data["available_operations"]}
    assert {"docx_to_txt", "docx_metadata"}.issubset(avail_ops)

    # 1. docx_to_txt
    _, txt_bytes = _run_job_to_completion(
        client, runner, token=token, input_file_id=file_id, operation="docx_to_txt"
    )
    decoded = txt_bytes.decode("utf-8")
    assert "First heading line" in decoded
    assert "café résumé" in decoded
    assert "Row1A | Row1B" in decoded

    # 2. docx_metadata
    _, meta_bytes = _run_job_to_completion(
        client, runner, token=token, input_file_id=file_id, operation="docx_metadata"
    )
    report = json.loads(meta_bytes.decode("utf-8"))
    assert report["paragraph_count"] == 2
    assert report["table_count"] == 1
    assert report["core_properties"]["title"] == "Engineering Spec"


def test_pdf_to_txt_docx_images_split_merge_and_metadata(
    client: TestClient,
    runner: JobExecutionRunner,
) -> None:
    pdf_bytes = make_pdf_bytes(
        ["Page One Alpha", "Page Two Beta", "Page Three Gamma"],
        title="Multi Page Sample",
        author="QA Suite",
    )
    up_data, token = _upload_and_assert(
        client,
        filename="Multi Page.pdf",
        content=pdf_bytes,
        mime="application/pdf",
    )
    pdf_id = up_data["file"]["file_id"]

    # 1. PDF -> TXT
    _, txt_bytes = _run_job_to_completion(
        client, runner, token=token, input_file_id=pdf_id, operation="pdf_to_txt"
    )
    txt = txt_bytes.decode("utf-8")
    assert "Page One Alpha" in txt and "Page Three Gamma" in txt

    # 2. PDF -> DOCX
    job_docx, docx_bytes = _run_job_to_completion(
        client, runner, token=token, input_file_id=pdf_id, operation="pdf_to_docx"
    )
    assert "caveat" in (job_docx["output_metadata"] or {})
    parsed_docx = DocxDocument(io.BytesIO(docx_bytes))
    full_docx_text = "\n".join(p.text for p in parsed_docx.paragraphs)
    assert "Page One Alpha" in full_docx_text

    # 3. PDF -> PNG (pages 1-2 -> ZIP)
    job_png, png_zip_bytes = _run_job_to_completion(
        client,
        runner,
        token=token,
        input_file_id=pdf_id,
        operation="pdf_to_png",
        parameters={"dpi": 100, "page_ranges": "1-2"},
    )
    assert job_png["output_format"] == "zip"
    with zipfile.ZipFile(io.BytesIO(png_zip_bytes), "r") as zf:
        names = sorted(zf.namelist())
        assert len(names) == 2
        with Image.open(io.BytesIO(zf.read(names[0]))) as img:
            assert img.format == "PNG"
            assert img.width > 100

    # 4. PDF -> JPG (single page -> direct JPEG)
    job_jpg, jpg_bytes = _run_job_to_completion(
        client,
        runner,
        token=token,
        input_file_id=pdf_id,
        operation="pdf_to_jpg",
        parameters={"dpi": 96, "page_ranges": "2"},
    )
    assert job_jpg["output_format"] == "jpg"
    with Image.open(io.BytesIO(jpg_bytes)) as img:
        assert img.format == "JPEG"

    # 5. PDF split (single range -> PDF; multi range -> ZIP)
    job_split_one, split_pdf_bytes = _run_job_to_completion(
        client,
        runner,
        token=token,
        input_file_id=pdf_id,
        operation="pdf_split",
        parameters={"page_ranges": "2-3"},
    )
    assert job_split_one["output_format"] == "pdf"
    reader = PdfReader(io.BytesIO(split_pdf_bytes))
    assert len(reader.pages) == 2
    assert "Page Two Beta" in reader.pages[0].extract_text()

    job_split_multi, split_zip_bytes = _run_job_to_completion(
        client,
        runner,
        token=token,
        input_file_id=pdf_id,
        operation="pdf_split",
        parameters={"page_ranges": "1, 3"},
    )
    assert job_split_multi["output_format"] == "zip"
    with zipfile.ZipFile(io.BytesIO(split_zip_bytes), "r") as zf:
        assert len(zf.namelist()) == 2

    # 6. PDF merge (preserve order: pdf_id + second_pdf_id)
    pdf2_bytes = make_pdf_bytes(["Second File Page 1"])
    up2, _ = _upload_and_assert(
        client,
        filename="Second.pdf",
        content=pdf2_bytes,
        mime="application/pdf",
        session_token=token,
    )
    pdf2_id = up2["file"]["file_id"]
    _, merged_bytes = _run_job_to_completion(
        client,
        runner,
        token=token,
        input_file_id=pdf_id,
        additional_file_ids=[pdf2_id],
        operation="pdf_merge",
    )
    with pymupdf.open(stream=merged_bytes, filetype="pdf") as merged_doc:
        assert len(merged_doc) == 4
        assert "Page One Alpha" in merged_doc[0].get_text()
        assert "Second File Page 1" in merged_doc[3].get_text()

    # 7. PDF metadata
    _, meta_bytes = _run_job_to_completion(
        client, runner, token=token, input_file_id=pdf_id, operation="pdf_metadata"
    )
    meta_report = json.loads(meta_bytes.decode("utf-8"))
    assert meta_report["page_count"] == 3
    assert meta_report["document_info"]["title"] == "Multi Page Sample"


def test_xlsx_and_csv_conversions_and_metadata(client: TestClient, runner: JobExecutionRunner) -> None:
    xlsx_bytes = make_xlsx_bytes(
        {
            "Sales": [["Product", "Qty"], ["Widget", 10], ["Gadget", 25]],
            "Summary": [["Total", 35]],
        },
        title="Annual Ledger",
    )
    up_xlsx, token = _upload_and_assert(
        client,
        filename="ledger.xlsx",
        content=xlsx_bytes,
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    xlsx_id = up_xlsx["file"]["file_id"]

    # 1. XLSX -> CSV (single named sheet -> direct CSV)
    job_csv_single, csv_bytes = _run_job_to_completion(
        client,
        runner,
        token=token,
        input_file_id=xlsx_id,
        operation="xlsx_to_csv",
        parameters={"sheet_name": "Summary"},
    )
    assert job_csv_single["output_format"] == "csv"
    rows = list(csv.reader(io.StringIO(csv_bytes.decode("utf-8"))))
    assert rows == [["Total", "35"]]

    # 2. XLSX -> CSV (all sheets -> ZIP preserving sheet names)
    job_csv_all, csv_zip = _run_job_to_completion(
        client,
        runner,
        token=token,
        input_file_id=xlsx_id,
        operation="xlsx_to_csv",
    )
    assert job_csv_all["output_format"] == "zip"
    with zipfile.ZipFile(io.BytesIO(csv_zip), "r") as zf:
        assert len(zf.namelist()) == 2

    # 3. XLSX metadata
    _, xlsx_meta_bytes = _run_job_to_completion(
        client, runner, token=token, input_file_id=xlsx_id, operation="xlsx_metadata"
    )
    xlsx_meta = json.loads(xlsx_meta_bytes.decode("utf-8"))
    assert xlsx_meta["sheet_names"] == ["Sales", "Summary"]

    # 4. CSV -> XLSX
    csv_payload = b"id,name,score\n0042,Alice,99.5\n0043,Bob,87\n"
    up_csv, _ = _upload_and_assert(
        client,
        filename="students.csv",
        content=csv_payload,
        mime="text/csv",
        session_token=token,
    )
    csv_id = up_csv["file"]["file_id"]
    _, out_xlsx_bytes = _run_job_to_completion(
        client,
        runner,
        token=token,
        input_file_id=csv_id,
        operation="csv_to_xlsx",
        parameters={"sheet_name": "Scores"},
    )
    wb = openpyxl.load_workbook(io.BytesIO(out_xlsx_bytes))
    assert wb.sheetnames == ["Scores"]
    ws = wb["Scores"]
    assert ws["A2"].value == "0042"  # Leading zero string preserved
    assert ws["C2"].value == 99.5    # Numeric float preserved
    wb.close()


def test_office_to_pdf_missing_dependency_or_live_conversion(
    client: TestClient,
    runner: JobExecutionRunner,
) -> None:
    container = client.app.state.container
    lo_conv = LibreOfficeConverter(container.settings)
    lo_installed, _ = lo_conv.is_available()

    up_docx, token = _upload_and_assert(
        client,
        filename="brief.docx",
        content=make_docx_bytes(["Office to PDF verification"]),
        mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    docx_id = up_docx["file"]["file_id"]

    if not lo_installed:
        unavail = {op["operation"]: op for op in up_docx["unavailable_operations"]}
        assert "docx_to_pdf" in unavail
        assert "libreoffice" in unavail["docx_to_pdf"]["missing_dependencies"]

        resp = client.post(
            "/api/v1/jobs",
            json={"input_file_id": docx_id, "operation": "docx_to_pdf"},
            headers={SESSION_HEADER_NAME: token},
        )
        assert resp.status_code == 503
        assert resp.json()["error"]["code"] == "MISSING_DEPENDENCY"
    else:
        job_data, pdf_bytes = _run_job_to_completion(
            client, runner, token=token, input_file_id=docx_id, operation="docx_to_pdf"
        )
        assert job_data["output_format"] == "pdf"
        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
            assert len(doc) >= 1


def test_live_libreoffice_pptx_to_pdf_if_installed(client: TestClient, runner: JobExecutionRunner) -> None:
    container = client.app.state.container
    available, _ = LibreOfficeConverter(container.settings).is_available()
    if not available:
        pytest.skip("LibreOffice headless (soffice) is not installed in this environment.")

    up_pptx, token = _upload_and_assert(
        client,
        filename="slides café.pptx",
        content=make_pptx_bytes(["Slide One — Quarterly Review", "Slide Two — Summary"]),
        mime="application/vnd.openxmlformats-officedocument.presentationml.presentation",
    )
    assert "pptx_to_pdf" in {op["operation"] for op in up_pptx["available_operations"]}
    job_data, pdf_bytes = _run_job_to_completion(
        client,
        runner,
        token=token,
        input_file_id=up_pptx["file"]["file_id"],
        operation="pptx_to_pdf",
    )
    assert job_data["output_format"] == "pdf"
    assert pdf_bytes.startswith(b"%PDF-")
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        assert len(doc) == 2
        assert "Quarterly Review" in doc[0].get_text()


def test_live_libreoffice_xlsx_to_pdf_if_installed(client: TestClient, runner: JobExecutionRunner) -> None:
    container = client.app.state.container
    available, _ = LibreOfficeConverter(container.settings).is_available()
    if not available:
        pytest.skip("LibreOffice headless (soffice) is not installed in this environment.")

    up_xlsx, token = _upload_and_assert(
        client,
        filename="ledger résumé.xlsx",
        content=make_xlsx_bytes({
            "Revenue": [["Quarter", "Amount"], ["Q1", 1250], ["Q2", 1890]],
            "Summary": [["Total", 3140]],
        }),
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    assert "xlsx_to_pdf" in {op["operation"] for op in up_xlsx["available_operations"]}
    job_data, pdf_bytes = _run_job_to_completion(
        client,
        runner,
        token=token,
        input_file_id=up_xlsx["file"]["file_id"],
        operation="xlsx_to_pdf",
    )
    assert job_data["output_format"] == "pdf"
    assert pdf_bytes.startswith(b"%PDF-")
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        assert len(doc) >= 2
        combined = "\n".join(p.get_text() for p in doc)
        assert "1250" in combined and "3140" in combined


def test_live_libreoffice_failed_conversion_cleans_temp_dirs(
    client: TestClient,
    runner: JobExecutionRunner,
) -> None:
    import tempfile
    from pathlib import Path
    from app.database.models.file import StoredFile

    container = client.app.state.container
    available, _ = LibreOfficeConverter(container.settings).is_available()
    if not available:
        pytest.skip("LibreOffice headless (soffice) is not installed in this environment.")

    temp_root = Path(tempfile.gettempdir())
    before_lo = {p.name for p in temp_root.glob("lo_*")}

    # Upload a valid DOCX, then replace stored bytes on disk with invalid payload to force a live LibreOffice failure
    up_docx, token = _upload_and_assert(
        client,
        filename="corrupt_after_upload.docx",
        content=make_docx_bytes(["Valid header before corruption"]),
        mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    file_id = up_docx["file"]["file_id"]
    with container.session_factory() as db:
        rec = db.get(StoredFile, file_id)
        assert rec is not None
        # Write malformed PKZIP/OOXML bytes (not ASCII text, which LibreOffice imports via fallback text filter)
        container.storage.put_bytes(b"PK\x03\x04" + b"\xff\x00\xfe\xab" * 64, rec.storage_key)

    job_resp = client.post(
        "/api/v1/jobs",
        json={"input_file_id": file_id, "operation": "docx_to_pdf"},
        headers={SESSION_HEADER_NAME: token},
    )
    assert job_resp.status_code == 201
    job_id = job_resp.json()["data"]["job_id"]

    runner.process_next_job("fail-cleanup-worker")
    status_data = client.get(f"/api/v1/jobs/{job_id}", headers={SESSION_HEADER_NAME: token}).json()["data"]
    assert status_data["status"] == JobStatus.FAILED.value
    assert status_data["error_code"] == "PROCESSING_FAILED"
    assert "C:\\" not in json.dumps(status_data)

    # Confirm zero leftover temp dirs in storage/tmp and %TEMP%/lo_*
    assert [p for p in container.storage.tmp_dir.iterdir() if p.is_dir()] == []
    after_lo = {p.name for p in temp_root.glob("lo_*")}
    assert (after_lo - before_lo) == set()


def test_job_cancellation_retry_delete_and_cleanup_lifecycle(
    client: TestClient,
    runner: JobExecutionRunner,
) -> None:
    up, token = _upload_and_assert(
        client,
        filename="lifecycle.pdf",
        content=make_pdf_bytes(["Lifecycle test"]),
        mime="application/pdf",
    )
    file_id = up["file"]["file_id"]

    # Create job -> while QUEUED, file deletion must be blocked (409)
    job_resp = client.post(
        "/api/v1/jobs",
        json={"input_file_id": file_id, "operation": "pdf_to_txt"},
        headers={SESSION_HEADER_NAME: token},
    )
    assert job_resp.status_code == 201
    job_id = job_resp.json()["data"]["job_id"]

    del_blocked = client.delete(f"/api/v1/files/{file_id}", headers={SESSION_HEADER_NAME: token})
    assert del_blocked.status_code == 409

    # Cancel queued job
    cancel_resp = client.post(f"/api/v1/jobs/{job_id}/cancel", headers={SESSION_HEADER_NAME: token})
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["data"]["status"] == JobStatus.CANCELLED.value

    # Worker should NOT execute a cancelled job
    assert runner.process_next_job("w") is None

    # Create a second job, simulate failure, and verify retry succeeds end-to-end
    job2_resp = client.post(
        "/api/v1/jobs",
        json={"input_file_id": file_id, "operation": "pdf_to_txt"},
        headers={SESSION_HEADER_NAME: token},
    )
    job2_id = job2_resp.json()["data"]["job_id"]

    container = client.app.state.container
    with container.session_factory() as db:
        job_rec = db.get(ProcessingJob, job2_id)
        assert job_rec is not None
        job_rec.status = JobStatus.FAILED.value
        job_rec.attempt_count = 1
        job_rec.error_code = "WORKER_ERROR"
        job_rec.error_message = "Simulated transient failure"
        db.commit()

    retry_resp = client.post(f"/api/v1/jobs/{job2_id}/retry", headers={SESSION_HEADER_NAME: token})
    assert retry_resp.status_code == 200
    assert retry_resp.json()["data"]["status"] == JobStatus.QUEUED.value

    runner.process_next_job("w")
    final_job = client.get(f"/api/v1/jobs/{job2_id}", headers={SESSION_HEADER_NAME: token}).json()["data"]
    assert final_job["status"] == JobStatus.COMPLETED.value

    # Test active-job cleanup protection and expired-file cleanup
    with container.session_factory() as db:
        file_rec = db.get(StoredFile, file_id)
        assert file_rec is not None
        storage_key = file_rec.storage_key
        file_rec.expires_at = utcnow() - timedelta(seconds=10)
        db.commit()

    report = container.cleanup_service.run_cleanup()
    assert report.purged_files >= 1
    assert container.storage.exists(storage_key) is False
