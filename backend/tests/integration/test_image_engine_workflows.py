"""Integration tests covering all Image Processing Engine workflows via API + Worker."""

from __future__ import annotations

import io
import json

import pillow_heif
import pymupdf
from fastapi.testclient import TestClient
from PIL import Image

from app.core.constants import JobStatus, SESSION_HEADER_NAME
from app.workers.worker import JobExecutionRunner
from tests.fixtures.builders import (
    make_exif_oriented_jpeg_bytes,
    make_heic_bytes,
    make_jpg_bytes,
    make_png_bytes,
    make_transparent_png_bytes,
    make_webp_bytes,
)

pillow_heif.register_heif_opener()


def _upload(client: TestClient, filename: str, content: bytes, mime: str, token: str | None = None) -> tuple[dict, str]:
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
) -> tuple[dict, bytes]:
    resp = client.post(
        "/api/v1/jobs",
        json={
            "input_file_id": file_id,
            "operation": operation,
            "parameters": parameters or {},
        },
        headers={SESSION_HEADER_NAME: token},
    )
    assert resp.status_code == 201, resp.text
    job_id = resp.json()["data"]["job_id"]
    runner.process_next_job("img-worker")
    status_resp = client.get(f"/api/v1/jobs/{job_id}", headers={SESSION_HEADER_NAME: token})
    assert status_resp.status_code == 200
    job_data = status_resp.json()["data"]
    assert job_data["status"] == JobStatus.COMPLETED.value, job_data
    dl = client.get(job_data["download_url"], headers={SESSION_HEADER_NAME: token})
    assert dl.status_code == 200
    return job_data, dl.content


def test_image_format_conversions_transparency_and_exif_orientation(
    client: TestClient,
    runner: JobExecutionRunner,
) -> None:
    # 1. PNG -> JPG with custom background_color for transparent pixels
    trans_png = make_transparent_png_bytes(100, 80)
    up_png, token = _upload(client, "Logo Café.png", trans_png, "image/png")
    png_id = up_png["file"]["file_id"]
    assert up_png["file"]["metadata"]["has_alpha"] is True

    j_p2j, jpg_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=png_id,
        operation="png_to_jpg",
        parameters={"quality": 92, "background_color": "#123456"},
    )
    assert j_p2j["output_metadata"]["transparency_flattened"] is True
    with Image.open(io.BytesIO(jpg_bytes)) as img:
        assert img.format == "JPEG"
        assert img.size == (100, 80)
        r, g, b = img.getpixel((1, 1))
        assert abs(r - 0x12) <= 12 and abs(g - 0x34) <= 12 and abs(b - 0x56) <= 12

    # 2. PNG -> WEBP (preserves alpha)
    _, webp_alpha_bytes = _run_job(
        client, runner, token=token, file_id=png_id, operation="png_to_webp", parameters={"lossless": True}
    )
    with Image.open(io.BytesIO(webp_alpha_bytes)) as img:
        assert img.format == "WEBP"
        assert img.size == (100, 80)
        assert img.mode == "RGBA"
        assert img.getpixel((0, 0))[3] == 0

    # 3. WEBP -> PNG (preserves alpha)
    up_webp, _ = _upload(client, "badge.webp", make_webp_bytes(64, 48, alpha=True), "image/webp", token=token)
    _, png_from_webp = _run_job(client, runner, token=token, file_id=up_webp["file"]["file_id"], operation="webp_to_png")
    with Image.open(io.BytesIO(png_from_webp)) as img:
        assert img.format == "PNG"
        assert img.size == (64, 48)
        assert img.mode == "RGBA"

    # 4. EXIF-oriented JPG (80x40 raw with orientation=6 -> 40x80 display) -> PNG and WEBP
    exif_jpg = make_exif_oriented_jpeg_bytes(80, 40, orientation=6)
    up_jpg, _ = _upload(client, "Camera Résumé.jpg", exif_jpg, "image/jpeg", token=token)
    jpg_id = up_jpg["file"]["file_id"]
    assert up_jpg["file"]["metadata"]["display_width"] == 40
    assert up_jpg["file"]["metadata"]["display_height"] == 80

    j_j2p, png_from_jpg = _run_job(client, runner, token=token, file_id=jpg_id, operation="jpg_to_png")
    assert j_j2p["output_metadata"]["exif_orientation_applied"] == 6
    with Image.open(io.BytesIO(png_from_jpg)) as img:
        assert img.format == "PNG"
        assert img.size == (40, 80)

    _, webp_from_jpg = _run_job(client, runner, token=token, file_id=jpg_id, operation="jpg_to_webp")
    with Image.open(io.BytesIO(webp_from_jpg)) as img:
        assert img.format == "WEBP"
        assert img.size == (40, 80)

    # 5. HEIC -> JPG and HEIC -> PNG
    heic_bytes = make_heic_bytes(64, 48, alpha=True, orientation=6)
    up_heic, _ = _upload(client, "iPhone Photo.heic", heic_bytes, "image/heic", token=token)
    heic_id = up_heic["file"]["file_id"]
    assert {"heic_to_jpg", "heic_to_png", "image_metadata", "image_to_pdf"}.issubset(
        {op["operation"] for op in up_heic["available_operations"]}
    )

    _, jpg_from_heic = _run_job(
        client,
        runner,
        token=token,
        file_id=heic_id,
        operation="heic_to_jpg",
        parameters={"background_color": "#FFFFFF"},
    )
    with Image.open(io.BytesIO(jpg_from_heic)) as img:
        assert img.format == "JPEG"
        assert img.size == (48, 64)

    _, png_from_heic = _run_job(client, runner, token=token, file_id=heic_id, operation="heic_to_png")
    with Image.open(io.BytesIO(png_from_heic)) as img:
        assert img.format == "PNG"
        assert img.size == (48, 64)
        assert img.mode == "RGBA"


def test_image_compression_resize_crop_rotate_flip_and_utilities(
    client: TestClient,
    runner: JobExecutionRunner,
) -> None:
    # 1. Compression on detailed large PNG/JPEG + bloat prevention on already-tiny PNG
    mandel = Image.effect_mandelbrot((900, 600), (-2.0, -1.5, 1.0, 1.5), 64).convert("RGB")
    jbuf = io.BytesIO()
    mandel.save(jbuf, format="JPEG", quality=98)
    raw_large_jpg = jbuf.getvalue()

    up_large, token = _upload(client, "Mandelbrot Large.jpg", raw_large_jpg, "image/jpeg")
    large_id = up_large["file"]["file_id"]

    j_comp, comp_jpg = _run_job(
        client, runner, token=token, file_id=large_id, operation="image_compress", parameters={"quality": 55}
    )
    assert j_comp["output_format"] == "jpg"
    assert len(comp_jpg) < len(raw_large_jpg)
    assert j_comp["output_metadata"]["preserved_original"] is False
    assert j_comp["output_metadata"]["size_reduction_bytes"] > 0
    with Image.open(io.BytesIO(comp_jpg)) as img:
        assert img.size == (900, 600)

    # Re-encoding an already heavily compressed Q25 JPEG at Q95 would inflate size -> intelligently preserves original
    lowq_buf = io.BytesIO()
    mandel.save(lowq_buf, format="JPEG", quality=25, optimize=True)
    lowq_jpg = lowq_buf.getvalue()
    up_lowq, _ = _upload(client, "already_compact.jpg", lowq_jpg, "image/jpeg", token=token)
    j_lowq_comp, lowq_comp_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=up_lowq["file"]["file_id"],
        operation="image_compress",
        parameters={"quality": 95},
    )
    assert j_lowq_comp["output_metadata"]["preserved_original"] is True
    assert lowq_comp_bytes == lowq_jpg

    # PNG optimization & WebP compression
    up_png_opt, _ = _upload(client, "opt.png", make_png_bytes(120, 120), "image/png", token=token)
    j_png_opt, _ = _run_job(client, runner, token=token, file_id=up_png_opt["file"]["file_id"], operation="image_compress")
    assert j_png_opt["output_format"] == "png"

    up_webp_opt, _ = _upload(client, "opt.webp", make_webp_bytes(120, 120), "image/webp", token=token)
    j_webp_opt, _ = _run_job(
        client,
        runner,
        token=token,
        file_id=up_webp_opt["file"]["file_id"],
        operation="image_compress",
        parameters={"quality": 60},
    )
    assert j_webp_opt["output_format"] == "webp"

    # 2. Resizing (aspect-locked, unlocked, and percentage)
    j_res, res_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=large_id,
        operation="image_resize",
        parameters={"width": 300, "height": 300, "maintain_aspect_ratio": True, "resampling": "lanczos"},
    )
    assert j_res["output_format"] == "jpg"
    with Image.open(io.BytesIO(res_bytes)) as img:
        assert img.size == (300, 200)

    _, pct_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=large_id,
        operation="image_resize",
        parameters={"scale_percent": 50},
    )
    with Image.open(io.BytesIO(pct_bytes)) as img:
        assert img.size == (450, 300)

    # 3. Crop, Rotate, Flip
    _, crop_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=large_id,
        operation="image_crop",
        parameters={"left": 100, "top": 50, "right": 400, "bottom": 250},
    )
    with Image.open(io.BytesIO(crop_bytes)) as img:
        assert img.size == (300, 200)

    _, rot_bytes = _run_job(
        client, runner, token=token, file_id=large_id, operation="image_rotate", parameters={"angle": 90}
    )
    with Image.open(io.BytesIO(rot_bytes)) as img:
        assert img.size == (600, 900)

    _, flip_bytes = _run_job(
        client, runner, token=token, file_id=large_id, operation="image_flip", parameters={"direction": "vertical"}
    )
    with Image.open(io.BytesIO(flip_bytes)) as img:
        assert img.size == (900, 600)

    # 4. Metadata extraction, EXIF stripping, Image -> PDF on EXIF-tagged JPEG
    exif_jpg = make_exif_oriented_jpeg_bytes(80, 40, orientation=6)
    up_exif, _ = _upload(client, "日本語 写真 2026.jpg", exif_jpg, "image/jpeg", token=token)
    exif_id = up_exif["file"]["file_id"]

    _, meta_bytes = _run_job(client, runner, token=token, file_id=exif_id, operation="image_metadata")
    meta_json = json.loads(meta_bytes.decode("utf-8"))
    assert meta_json["width"] == 80
    assert meta_json["display_width"] == 40
    assert meta_json["exif"]["Make"] == "TestCameraCorp"
    assert "C:\\" not in json.dumps(meta_json)

    j_strip, stripped_bytes = _run_job(client, runner, token=token, file_id=exif_id, operation="image_strip_exif")
    assert j_strip["output_metadata"]["exif_removed"] is True
    assert j_strip["output_metadata"]["exif_tag_count_after"] == 0
    with Image.open(io.BytesIO(stripped_bytes)) as clean_img:
        assert clean_img.size == (40, 80)  # Orientation baked before stripping
        assert len(clean_img.getexif()) == 0

    _, pdf_bytes = _run_job(
        client, runner, token=token, file_id=exif_id, operation="image_to_pdf", parameters={"page_size": "a4"}
    )
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as pdf_doc:
        assert len(pdf_doc) == 1
        assert len(pdf_doc[0].get_images()) == 1

    # 5. Atomic batch jobs + cancellation + zero leftover temp dirs
    batch_resp = client.post(
        "/api/v1/jobs/batch",
        json={
            "jobs": [
                {"input_file_id": exif_id, "operation": "image_flip", "parameters": {"direction": "horizontal"}},
                {"input_file_id": exif_id, "operation": "jpg_to_webp", "parameters": {"quality": 80}},
            ]
        },
        headers={SESSION_HEADER_NAME: token},
    )
    assert batch_resp.status_code == 201
    for _ in range(2):
        done = runner.process_next_job("batch-img-worker")
        assert done is not None and done.status == JobStatus.COMPLETED.value

    cancel_job = client.post(
        "/api/v1/jobs",
        json={"input_file_id": exif_id, "operation": "jpg_to_png"},
        headers={SESSION_HEADER_NAME: token},
    ).json()["data"]["job_id"]
    c_resp = client.post(f"/api/v1/jobs/{cancel_job}/cancel", headers={SESSION_HEADER_NAME: token})
    assert c_resp.status_code == 200
    assert c_resp.json()["data"]["status"] == JobStatus.CANCELLED.value

    container = client.app.state.container
    assert [p for p in container.storage.tmp_dir.iterdir() if p.is_dir()] == []
