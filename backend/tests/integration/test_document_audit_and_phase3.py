"""Phase 2 audit edge-case tests and Phase 3/4 new document utility integration tests."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import openpyxl
import pymupdf
from docx import Document as DocxDocument
from fastapi.testclient import TestClient
from PIL import Image

from app.core.constants import JobStatus, SESSION_HEADER_NAME
from app.database.models.job import ProcessingJob
from app.workers.worker import JobExecutionRunner
from tests.fixtures.builders import make_docx_bytes, make_pdf_bytes, make_xlsx_bytes


def _upload(client: TestClient, filename: str, content: bytes, mime: str, token: str | None = None):
    headers = {SESSION_HEADER_NAME: token} if token else {}
    resp = client.post(
        "/api/v1/uploads",
        files={"file": (filename, content, mime)},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()["data"]
    return data, token or data["session_token"]


def _run_job(
    client: TestClient,
    runner: JobExecutionRunner,
    *,
    token: str,
    file_id: str,
    operation: str,
    parameters: dict | None = None,
    additional_file_ids: list[str] | None = None,
) -> tuple[dict, bytes | None]:
    resp = client.post(
        "/api/v1/jobs",
        json={
            "input_file_id": file_id,
            "additional_file_ids": additional_file_ids or [],
            "operation": operation,
            "parameters": parameters or {},
        },
        headers={SESSION_HEADER_NAME: token},
    )
    assert resp.status_code == 201, resp.text
    job_id = resp.json()["data"]["job_id"]
    runner.process_next_job("audit-worker")
    status_resp = client.get(f"/api/v1/jobs/{job_id}", headers={SESSION_HEADER_NAME: token})
    assert status_resp.status_code == 200
    job_data = status_resp.json()["data"]
    if job_data["status"] == JobStatus.COMPLETED.value:
        dl = client.get(job_data["download_url"], headers={SESSION_HEADER_NAME: token})
        assert dl.status_code == 200
        return job_data, dl.content
    return job_data, None


def _make_image_heavy_pdf_bytes(pages: int = 2) -> bytes:
    """Create a PDF with high-res PNG raster images to test compression profiles."""
    doc = pymupdf.open()
    base_img = Image.effect_mandelbrot((1200, 1200), (-2.0, -1.5, 1.0, 1.5), 64).convert("RGB")
    buf = io.BytesIO()
    base_img.save(buf, format="PNG")
    png_bytes = buf.getvalue()
    for i in range(pages):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 40), f"Image page {i + 1}")
        page.insert_image(pymupdf.Rect(72, 72, 500, 500), stream=png_bytes)
    data = doc.tobytes()
    doc.close()
    return data


def test_phase2_empty_corrupt_unicode_and_large_document_edge_cases(
    client: TestClient,
    runner: JobExecutionRunner,
) -> None:
    container = client.app.state.container

    # 1. Valid blank-page PDF -> pdf_to_txt, pdf_to_docx, pdf_metadata
    blank_pdf_doc = pymupdf.open()
    blank_pdf_doc.new_page()
    blank_pdf = blank_pdf_doc.tobytes()
    blank_pdf_doc.close()

    up_blank_pdf, token = _upload(client, "blank page.pdf", blank_pdf, "application/pdf")
    job_txt, txt_bytes = _run_job(client, runner, token=token, file_id=up_blank_pdf["file"]["file_id"], operation="pdf_to_txt")
    assert job_txt["output_metadata"]["likely_scanned"] is True
    assert b"--- Page 1 ---" in txt_bytes

    job_docx, docx_out = _run_job(client, runner, token=token, file_id=up_blank_pdf["file"]["file_id"], operation="pdf_to_docx")
    assert job_docx["status"] == JobStatus.COMPLETED.value
    assert len(DocxDocument(io.BytesIO(docx_out)).sections) >= 1

    # 2. Valid 0-paragraph DOCX -> docx_to_txt, docx_metadata
    empty_docx = make_docx_bytes([])
    up_empty_docx, _ = _upload(
        client,
        "Empty — Word File.docx",
        empty_docx,
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        token=token,
    )
    job_dtxt, dtxt_bytes = _run_job(client, runner, token=token, file_id=up_empty_docx["file"]["file_id"], operation="docx_to_txt")
    assert job_dtxt["status"] == JobStatus.COMPLETED.value
    assert dtxt_bytes == b""

    # 3. Corrupted OOXML internals (valid ZIP container with malformed word/document.xml)
    bad_ooxml = io.BytesIO()
    with zipfile.ZipFile(bad_ooxml, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types></Types>")
        zf.writestr("word/document.xml", "<broken-xml")
    bad_resp = client.post(
        "/api/v1/uploads",
        files={"file": ("broken_inner.docx", bad_ooxml.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        headers={SESSION_HEADER_NAME: token},
    )
    assert bad_resp.status_code == 400
    assert bad_resp.json()["error"]["code"] == "CORRUPTED_FILE"

    # 4. Non-Latin Unicode + spaces filename download header check
    uni_pdf, _ = _upload(client, "日本語 レポート 2026.pdf", make_pdf_bytes(["Unicode title test"]), "application/pdf", token=token)
    dl_uni = client.get(f"/api/v1/downloads/{uni_pdf['file']['file_id']}", headers={SESSION_HEADER_NAME: token})
    assert dl_uni.status_code == 200
    disp = dl_uni.headers["Content-Disposition"]
    assert 'filename="2026.pdf"' in disp
    assert "filename*=UTF-8''" in disp

    # 5. Multi-sheet XLSX with Unicode/spaces in sheet names + 1,500-row CSV within limits
    multi_xlsx = make_xlsx_bytes({
        "Sales Q1 — Café": [["Item", "Qty"], ["Latte", 120]],
        "Résumé Summary": [["Total", 120]],
        "Empty Sheet": [],
    })
    up_mx, _ = _upload(
        client,
        "Multi Sheet Workbook.xlsx",
        multi_xlsx,
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        token=token,
    )
    j_csv, zip_bytes = _run_job(client, runner, token=token, file_id=up_mx["file"]["file_id"], operation="xlsx_to_csv")
    assert j_csv["output_format"] == "zip"
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        assert len(zf.namelist()) == 3

    large_csv_lines = ["id,value"] + [f"row_{i},{i * 10}" for i in range(1500)]
    up_lcsv, _ = _upload(client, "large dataset.csv", ("\n".join(large_csv_lines) + "\n").encode("utf-8"), "text/csv", token=token)
    j_lxlsx, lxlsx_bytes = _run_job(client, runner, token=token, file_id=up_lcsv["file"]["file_id"], operation="csv_to_xlsx")
    assert j_lxlsx["output_metadata"]["row_count"] == 1501
    wb = openpyxl.load_workbook(io.BytesIO(lxlsx_bytes), read_only=True)
    assert wb.active.max_row == 1501
    wb.close()

    # 6. Temporary directory cleanup check: tmp_dir must contain zero leftover work_* dirs
    tmp_children = [p for p in container.storage.tmp_dir.iterdir() if p.is_dir()]
    assert tmp_children == []


def test_phase3_pdf_compress_extract_rotate_encrypt_decrypt_and_txt_to_pdf(
    client: TestClient,
    runner: JobExecutionRunner,
) -> None:
    # 1. PDF Extract & Rotate
    src_pdf = make_pdf_bytes(["Page 1", "Page 2", "Page 3", "Page 4"], title="Source")
    up_pdf, token = _upload(client, "Source Document.pdf", src_pdf, "application/pdf")
    pdf_id = up_pdf["file"]["file_id"]

    # Extract pages in custom order: 3, 1-2 -> 3 pages
    j_ext, ext_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=pdf_id,
        operation="pdf_extract_pages",
        parameters={"page_ranges": "3, 1-2"},
    )
    assert j_ext["output_metadata"]["extracted_pages"] == [3, 1, 2]
    with pymupdf.open(stream=ext_bytes, filetype="pdf") as d_ext:
        assert len(d_ext) == 3
        assert "Page 3" in d_ext[0].get_text()
        assert "Page 1" in d_ext[1].get_text()
        assert "Page 2" in d_ext[2].get_text()

    # Rotate pages 1 and 3 by 90 degrees
    j_rot, rot_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=pdf_id,
        operation="pdf_rotate",
        parameters={"angle": 90, "page_ranges": "1, 3"},
    )
    assert j_rot["output_metadata"]["rotated_pages"] == [1, 3]
    with pymupdf.open(stream=rot_bytes, filetype="pdf") as d_rot:
        assert d_rot[0].rotation == 90
        assert d_rot[1].rotation == 0
        assert d_rot[2].rotation == 90
        assert d_rot[3].rotation == 0

    # Invalid rotation angle rejected at submission
    bad_rot = client.post(
        "/api/v1/jobs",
        json={"input_file_id": pdf_id, "operation": "pdf_rotate", "parameters": {"angle": 45}},
        headers={SESSION_HEADER_NAME: token},
    )
    assert bad_rot.status_code == 422

    # 2. PDF Compression (low, medium, high on image-embedded PDF)
    img_pdf = _make_image_heavy_pdf_bytes(pages=2)
    up_img_pdf, _ = _upload(client, "heavy_images.pdf", img_pdf, "application/pdf", token=token)
    heavy_id = up_img_pdf["file"]["file_id"]

    j_low, low_bytes = _run_job(client, runner, token=token, file_id=heavy_id, operation="pdf_compress", parameters={"profile": "low"})
    j_high, high_bytes = _run_job(client, runner, token=token, file_id=heavy_id, operation="pdf_compress", parameters={"profile": "high"})
    assert j_low["output_metadata"]["profile"] == "low"
    assert j_high["output_metadata"]["profile"] == "high"
    assert len(high_bytes) < len(img_pdf)
    assert j_high["output_metadata"]["compressed_size_bytes"] == len(high_bytes)
    with pymupdf.open(stream=high_bytes, filetype="pdf") as d_comp:
        assert len(d_comp) == 2

    # 3. PDF Encrypt -> Upload Encrypted -> Capability Isolation -> Decrypt (Wrong & Right Password)
    secret_pw = "SuperSecret!2026"
    j_enc, enc_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=pdf_id,
        operation="pdf_encrypt",
        parameters={"user_password": secret_pw, "encryption_level": "aes256"},
    )
    assert j_enc["output_metadata"]["encrypted"] is True
    # Password MUST be redacted in API responses and scrubbed in DB
    assert j_enc["parameters"]["user_password"] == "***"
    assert secret_pw not in json.dumps(j_enc)

    container = client.app.state.container
    with container.session_factory() as db:
        db_job = db.get(ProcessingJob, j_enc["job_id"])
        assert db_job is not None
        assert db_job.parameters_json.get("user_password") == "***"

    # Re-upload encrypted PDF
    up_enc, _ = _upload(client, "protected.pdf", enc_bytes, "application/pdf", token=token)
    enc_id = up_enc["file"]["file_id"]
    assert up_enc["file"]["metadata"]["encrypted"] is True
    assert [op["operation"] for op in up_enc["available_operations"]] == ["pdf_decrypt"]

    # Wrong password fails cleanly with INVALID_PARAMETERS without leaking secret
    j_bad_dec, _ = _run_job(
        client,
        runner,
        token=token,
        file_id=enc_id,
        operation="pdf_decrypt",
        parameters={"password": "WrongPassword"},
    )
    assert j_bad_dec["status"] == JobStatus.FAILED.value
    assert j_bad_dec["error_code"] == "INVALID_PARAMETERS"
    assert "WrongPassword" not in json.dumps(j_bad_dec)

    # Correct password decrypts cleanly
    j_dec, dec_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=enc_id,
        operation="pdf_decrypt",
        parameters={"password": secret_pw},
    )
    assert j_dec["status"] == JobStatus.COMPLETED.value
    assert j_dec["output_metadata"]["decrypted"] is True
    assert secret_pw not in json.dumps(j_dec)
    with pymupdf.open(stream=dec_bytes, filetype="pdf") as d_dec:
        assert d_dec.is_encrypted is False
        assert len(d_dec) == 4
        assert "Page 1" in d_dec[0].get_text()

    # 4. TXT -> PDF (multi-page + HTML chars + Unicode + whitespace fallback)
    txt_content = (
        "<script>alert(1)</script> & café résumé €100\n\n"
        + "\n".join(f"Line {idx}: Utility Workspace plain text conversion test." for idx in range(90))
    ).encode("utf-8")
    up_txt, _ = _upload(client, "notes with spaces.txt", txt_content, "text/plain", token=token)
    assert [op["operation"] for op in up_txt["available_operations"]] == [
        "txt_to_pdf",
        "txt_cleanup",
        "txt_to_qr",
        "files_to_zip",
    ]

    j_t2p, t2p_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=up_txt["file"]["file_id"],
        operation="txt_to_pdf",
        parameters={"page_size": "letter", "font_size": 11, "monospace": True},
    )
    assert j_t2p["status"] == JobStatus.COMPLETED.value
    with pymupdf.open(stream=t2p_bytes, filetype="pdf") as d_t2p:
        assert len(d_t2p) >= 2
        p1_text = d_t2p[0].get_text()
        assert "<script>alert(1)</script>" in p1_text
        assert "café résumé €100" in p1_text

    # Whitespace-only TXT produces valid 1-page blank PDF
    up_ws, _ = _upload(client, "whitespace.txt", b"   \n\n  ", "text/plain", token=token)
    j_ws, ws_bytes = _run_job(client, runner, token=token, file_id=up_ws["file"]["file_id"], operation="txt_to_pdf")
    assert j_ws["status"] == JobStatus.COMPLETED.value
    with pymupdf.open(stream=ws_bytes, filetype="pdf") as d_ws:
        assert len(d_ws) == 1

    # Verify zero leftover workdirs even after a failed decrypt job
    assert [p for p in container.storage.tmp_dir.iterdir() if p.is_dir()] == []


def test_phase4_batch_jobs_and_render_limit_validation(
    client: TestClient,
    runner: JobExecutionRunner,
) -> None:
    up_pdf, token = _upload(
        client,
        "batch_source.pdf",
        make_pdf_bytes(["One", "Two", "Three"]),
        "application/pdf",
    )
    pdf_id = up_pdf["file"]["file_id"]

    # Atomic rejection if any item in batch has invalid parameters
    bad_batch = client.post(
        "/api/v1/jobs/batch",
        json={
            "jobs": [
                {"input_file_id": pdf_id, "operation": "pdf_to_txt"},
                {"input_file_id": pdf_id, "operation": "pdf_rotate", "parameters": {"angle": 123}},
            ]
        },
        headers={SESSION_HEADER_NAME: token},
    )
    assert bad_batch.status_code == 422
    assert client.get("/api/v1/jobs", headers={SESSION_HEADER_NAME: token}).json()["data"]["total_returned"] == 0

    # Valid batch submission
    good_batch = client.post(
        "/api/v1/jobs/batch",
        json={
            "jobs": [
                {"input_file_id": pdf_id, "operation": "pdf_to_txt"},
                {"input_file_id": pdf_id, "operation": "pdf_metadata"},
                {"input_file_id": pdf_id, "operation": "pdf_rotate", "parameters": {"angle": 180}},
            ]
        },
        headers={SESSION_HEADER_NAME: token},
    )
    assert good_batch.status_code == 201
    batch_data = good_batch.json()["data"]
    assert batch_data["total_created"] == 3

    for _ in range(3):
        res = runner.process_next_job("batch-worker")
        assert res is not None and res.status == JobStatus.COMPLETED.value

    # Render page limit enforced at submission time
    container = client.app.state.container
    original_cap = container.settings.max_pdf_pages_render
    container.settings.max_pdf_pages_render = 2
    try:
        over_render = client.post(
            "/api/v1/jobs",
            json={"input_file_id": pdf_id, "operation": "pdf_to_png"},
            headers={SESSION_HEADER_NAME: token},
        )
        assert over_render.status_code == 422
        assert over_render.json()["error"]["code"] == "INVALID_PARAMETERS"
    finally:
        container.settings.max_pdf_pages_render = original_cap
