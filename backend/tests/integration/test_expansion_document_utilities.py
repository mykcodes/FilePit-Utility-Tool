"""Integration and security tests for expanded Document, PPTX, JSON/CSV/TXT, QR, HTML, and ZIP operations."""

from __future__ import annotations

import csv
import io
import json
import zipfile

import pymupdf
from fastapi.testclient import TestClient
from PIL import Image

from app.core.constants import ErrorCode, JobStatus, SESSION_HEADER_NAME
from app.workers.worker import JobExecutionRunner
from tests.fixtures.builders import (
    make_pdf_bytes,
    make_png_bytes,
    make_pptx_bytes,
    make_zip_slip_bytes,
)


def _upload(client: TestClient, filename: str, content: bytes, mime: str, *, token: str | None = None):
    headers = {SESSION_HEADER_NAME: token} if token else {}
    resp = client.post(
        "/api/v1/uploads",
        files={"file": (filename, io.BytesIO(content), mime)},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()["data"]
    return data, data["session_token"]


def _run_job(
    client: TestClient,
    runner: JobExecutionRunner,
    *,
    token: str,
    file_id: str,
    operation: str,
    parameters: dict | None = None,
    additional_file_ids: list[str] | None = None,
):
    payload: dict = {
        "input_file_id": file_id,
        "operation": operation,
        "parameters": parameters or {},
    }
    if additional_file_ids:
        payload["additional_file_ids"] = additional_file_ids

    resp = client.post(
        "/api/v1/jobs",
        json=payload,
        headers={SESSION_HEADER_NAME: token},
    )
    assert resp.status_code == 201, resp.text
    job_id = resp.json()["data"]["job_id"]
    assert runner.process_next_job("expansion-doc-worker") is not None

    status_resp = client.get(f"/api/v1/jobs/{job_id}", headers={SESSION_HEADER_NAME: token})
    assert status_resp.status_code == 200
    job = status_resp.json()["data"]
    if job["status"] != JobStatus.COMPLETED.value:
        return job, b""

    dl_resp = client.get(
        f"/api/v1/downloads/{job['output_file_id']}",
        headers={SESSION_HEADER_NAME: token},
    )
    assert dl_resp.status_code == 200
    return job, dl_resp.content


def _make_pdf_with_embedded_image() -> bytes:
    doc = pymupdf.open()
    page1 = doc.new_page(width=400, height=400)
    page1.insert_text((40, 40), "Page with first embedded image")
    page1.insert_image(pymupdf.Rect(50, 80, 200, 200), stream=make_png_bytes(64, 48, (200, 60, 40)))
    page2 = doc.new_page(width=400, height=400)
    page2.insert_text((40, 40), "Page with second embedded image")
    page2.insert_image(pymupdf.Rect(50, 80, 150, 150), stream=make_png_bytes(32, 32, (40, 180, 90)))
    data = doc.tobytes()
    doc.close()
    return data


def test_expanded_pdf_utilities_end_to_end(client: TestClient, runner: JobExecutionRunner) -> None:
    pdf_bytes = make_pdf_bytes(["First Page", "Second Page", "Third Page", "Fourth Page"], title="Expanded PDF")
    up_pdf, token = _upload(client, "study notes.pdf", pdf_bytes, "application/pdf")
    pdf_id = up_pdf["file"]["file_id"]

    avail_ops = {op["operation"] for op in up_pdf["available_operations"]}
    assert {
        "pdf_page_numbers",
        "pdf_watermark",
        "pdf_reorder_pages",
        "pdf_extract_images",
        "pdf_to_html",
    }.issubset(avail_ops)

    # 1. pdf_page_numbers
    j_num, num_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=pdf_id,
        operation="pdf_page_numbers",
        parameters={
            "position": "bottom_right",
            "number_format": "page_n_of_total",
            "start_number": 5,
            "font_size": 11,
        },
    )
    assert j_num["status"] == JobStatus.COMPLETED.value
    with pymupdf.open(stream=num_bytes, filetype="pdf") as d_num:
        assert len(d_num) == 4
        assert "Page 5 of 8" in d_num[0].get_text()
        assert "Page 8 of 8" in d_num[3].get_text()

    # 2. pdf_watermark
    j_wm, wm_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=pdf_id,
        operation="pdf_watermark",
        parameters={"text": "CONFIDENTIAL 2026", "opacity": 0.3, "font_size": 36, "rotation": 45},
    )
    assert j_wm["status"] == JobStatus.COMPLETED.value
    with pymupdf.open(stream=wm_bytes, filetype="pdf") as d_wm:
        assert len(d_wm) == 4
        assert "CONFIDENTIAL" in d_wm[0].get_text()

    # 3. pdf_reorder_pages
    j_re, re_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=pdf_id,
        operation="pdf_reorder_pages",
        parameters={"page_order": "4, 2, 1"},
    )
    assert j_re["status"] == JobStatus.COMPLETED.value
    assert j_re["output_metadata"]["page_order"] == [4, 2, 1]
    with pymupdf.open(stream=re_bytes, filetype="pdf") as d_re:
        assert len(d_re) == 3
        assert "Fourth Page" in d_re[0].get_text()
        assert "Second Page" in d_re[1].get_text()
        assert "First Page" in d_re[2].get_text()

    # Out-of-range page rejected at validation
    bad_re = client.post(
        "/api/v1/jobs",
        json={"input_file_id": pdf_id, "operation": "pdf_reorder_pages", "parameters": {"page_order": "1, 99"}},
        headers={SESSION_HEADER_NAME: token},
    )
    assert bad_re.status_code == 422

    # 4. pdf_to_html
    j_html, html_bytes = _run_job(client, runner, token=token, file_id=pdf_id, operation="pdf_to_html")
    assert j_html["status"] == JobStatus.COMPLETED.value
    html_text = html_bytes.decode("utf-8")
    assert "<html" in html_text.lower()
    assert "First Page" in html_text

    # 5. pdf_extract_images (with embedded PNG + clean failure on image-free PDF)
    img_pdf = _make_pdf_with_embedded_image()
    up_img_pdf, _ = _upload(client, "with_image.pdf", img_pdf, "application/pdf", token=token)
    j_ext, zip_bytes = _run_job(
        client, runner, token=token, file_id=up_img_pdf["file"]["file_id"], operation="pdf_extract_images"
    )
    assert j_ext["status"] == JobStatus.COMPLETED.value
    assert j_ext["output_format"] == "zip"
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        names = zf.namelist()
        assert len(names) >= 1
        img = Image.open(io.BytesIO(zf.read(names[0])))
        assert img.size == (64, 48)

    j_no_img, _ = _run_job(client, runner, token=token, file_id=pdf_id, operation="pdf_extract_images")
    assert j_no_img["status"] == JobStatus.FAILED.value
    assert j_no_img["error_code"] == ErrorCode.INVALID_PARAMETERS.value


def test_html_to_pdf_sanitization_and_pptx_utilities(client: TestClient, runner: JobExecutionRunner) -> None:
    # Unsafe elements (<script>, remote URLs) must be stripped before offline static PDF rendering
    html_payload = (
        "<!DOCTYPE html><html><head><title>Report</title>"
        '<link rel="stylesheet" href="https://127.0.0.1/ssrf.css"></head>'
        "<body><h1>Semester Notes — Café</h1>"
        "<script>fetch('http://169.254.169.254/latest');</script>"
        '<p>Safe body paragraph.</p><img src="https://evil.example/track.png" alt="pixel">'
        "</body></html>"
    ).encode("utf-8")

    up_html, token = _upload(client, "lecture notes.html", html_payload, "text/html")
    assert up_html["file"]["detected_format"] == "html"
    assert "html_to_pdf" in {op["operation"] for op in up_html["available_operations"]}

    j_h2p, pdf_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=up_html["file"]["file_id"],
        operation="html_to_pdf",
        parameters={"page_size": "a4"},
    )
    assert j_h2p["status"] == JobStatus.COMPLETED.value
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as d_pdf:
        assert len(d_pdf) >= 1
        txt = d_pdf[0].get_text()
        assert "Semester Notes" in txt
        assert "Safe body paragraph" in txt
        assert "fetch(" not in txt

    # PPTX -> TXT and PPTX metadata
    pptx_bytes = make_pptx_bytes(["Slide One Title", "Slide Two — Unicode"], title="Deck Title")
    up_pptx, _ = _upload(
        client,
        "deck.pptx",
        pptx_bytes,
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        token=token,
    )
    pptx_id = up_pptx["file"]["file_id"]
    pptx_ops = {op["operation"] for op in up_pptx["available_operations"]}
    assert {"pptx_to_txt", "pptx_metadata"}.issubset(pptx_ops)

    j_ptxt, ptxt_bytes = _run_job(client, runner, token=token, file_id=pptx_id, operation="pptx_to_txt")
    assert j_ptxt["status"] == JobStatus.COMPLETED.value
    decoded = ptxt_bytes.decode("utf-8")
    assert "Slide One Title" in decoded
    assert "Slide Two" in decoded

    j_pmeta, pmeta_bytes = _run_job(client, runner, token=token, file_id=pptx_id, operation="pptx_metadata")
    assert j_pmeta["status"] == JobStatus.COMPLETED.value
    report = json.loads(pmeta_bytes.decode("utf-8"))
    assert report["slide_count"] == 2
    assert report["core_properties"]["title"] == "Deck Title"
    assert "storage" not in json.dumps(report).lower()


def test_json_csv_txt_qr_svg_security_and_zip_utilities(
    client: TestClient,
    runner: JobExecutionRunner,
    tmp_path,
) -> None:
    # 1. JSON format + JSON -> CSV -> JSON roundtrip
    raw_json = json.dumps([
        {"id": 1, "user": {"name": "Alice", "city": "Paris"}},
        {"id": 2, "user": {"name": "Bob", "city": "Tokyo"}},
    ]).encode("utf-8")
    up_json, token = _upload(client, "records.json", raw_json, "application/json")
    json_id = up_json["file"]["file_id"]
    assert up_json["file"]["detected_format"] == "json"

    j_pretty, pretty_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=json_id,
        operation="json_format",
        parameters={"mode": "pretty", "indent": 4, "sort_keys": True},
    )
    assert j_pretty["status"] == JobStatus.COMPLETED.value
    assert "\n    " in pretty_bytes.decode("utf-8")

    j_j2c, csv_bytes = _run_job(client, runner, token=token, file_id=json_id, operation="json_to_csv")
    assert j_j2c["status"] == JobStatus.COMPLETED.value
    rows = list(csv.reader(io.StringIO(csv_bytes.decode("utf-8"))))
    assert rows[0] == ["id", "user"]
    assert json.loads(rows[1][1]) == {"name": "Alice", "city": "Paris"}

    up_csv, _ = _upload(client, "flattened.csv", csv_bytes, "text/csv", token=token)
    j_c2j, json_out = _run_job(
        client,
        runner,
        token=token,
        file_id=up_csv["file"]["file_id"],
        operation="csv_to_json",
        parameters={"use_header": True},
    )
    assert j_c2j["status"] == JobStatus.COMPLETED.value
    parsed = json.loads(json_out.decode("utf-8"))
    assert len(parsed) == 2
    assert json.loads(parsed[1]["user"])["name"] == "Bob"

    # Malformed JSON upload rejected
    bad_json_resp = client.post(
        "/api/v1/uploads",
        files={"file": ("broken.json", io.BytesIO(b"{bad json"), "application/json")},
        headers={SESSION_HEADER_NAME: token},
    )
    assert bad_json_resp.status_code == 400
    assert bad_json_resp.json()["error"]["code"] == ErrorCode.CORRUPTED_FILE.value

    # 2. TXT cleanup & TXT -> QR (PNG and SVG)
    messy_txt = "\ufeffLine One   \r\n\r\nLINE ONE   \r\nLine Two\t \r\n".encode("utf-8")
    up_txt, _ = _upload(client, "notes.txt", messy_txt, "text/plain", token=token)
    txt_id = up_txt["file"]["file_id"]

    j_clean, clean_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=txt_id,
        operation="txt_cleanup",
        parameters={
            "line_endings": "lf",
            "strip_trailing_whitespace": True,
            "remove_empty_lines": True,
            "deduplicate_lines": True,
            "case_transform": "lowercase",
        },
    )
    assert j_clean["status"] == JobStatus.COMPLETED.value
    assert clean_bytes.decode("utf-8") == "line one\nline two\n"

    qr_src, _ = _upload(client, "qr link.txt", b"https://utility.local/item?id=42", "text/plain", token=token)
    j_qr_png, qr_png_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=qr_src["file"]["file_id"],
        operation="txt_to_qr",
        parameters={"output_format": "png", "scale": 6, "error_correction": "H"},
    )
    assert j_qr_png["status"] == JobStatus.COMPLETED.value
    assert j_qr_png["output_format"] == "png"
    with Image.open(io.BytesIO(qr_png_bytes)) as qr_img:
        assert qr_img.format == "PNG"
        assert qr_img.width > 50

    j_qr_svg, qr_svg_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=qr_src["file"]["file_id"],
        operation="txt_to_qr",
        parameters={"output_format": "svg"},
    )
    assert j_qr_svg["status"] == JobStatus.COMPLETED.value
    assert j_qr_svg["output_format"] == "svg"
    svg_str = qr_svg_bytes.decode("utf-8")
    assert "<svg" in svg_str.lower()
    assert "<script" not in svg_str.lower()

    # Direct untrusted SVG upload must stay blocked
    bad_svg = client.post(
        "/api/v1/uploads",
        files={"file": ("payload.svg", io.BytesIO(b"<svg xmlns='http://www.w3.org/2000/svg'></svg>"), "image/svg+xml")},
        headers={SESSION_HEADER_NAME: token},
    )
    assert bad_svg.status_code == 400
    assert bad_svg.json()["error"]["code"] == ErrorCode.UNSUPPORTED_FORMAT.value

    # 3. files_to_zip + zip_inspect + ZipSlip rejection
    j_zip, zip_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=qr_src["file"]["file_id"],
        operation="files_to_zip",
        additional_file_ids=[json_id],
    )
    assert j_zip["status"] == JobStatus.COMPLETED.value
    assert j_zip["output_format"] == "zip"
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        assert len(zf.namelist()) == 2

    up_zip, _ = _upload(client, "bundle.zip", zip_bytes, "application/zip", token=token)
    assert up_zip["file"]["detected_format"] == "zip"
    assert [op["operation"] for op in up_zip["available_operations"]] == ["zip_inspect"]
    j_zins, zins_bytes = _run_job(
        client, runner, token=token, file_id=up_zip["file"]["file_id"], operation="zip_inspect"
    )
    assert j_zins["status"] == JobStatus.COMPLETED.value
    z_report = json.loads(zins_bytes.decode("utf-8"))
    assert z_report["entry_count"] == 2

    evil_zip = make_zip_slip_bytes(tmp_path / "slip.zip")
    r_evil = client.post(
        "/api/v1/uploads",
        files={"file": ("slip.zip", io.BytesIO(evil_zip.read_bytes()), "application/zip")},
        headers={SESSION_HEADER_NAME: token},
    )
    assert r_evil.status_code == 400
    assert r_evil.json()["error"]["code"] == ErrorCode.ARCHIVE_UNSAFE.value
