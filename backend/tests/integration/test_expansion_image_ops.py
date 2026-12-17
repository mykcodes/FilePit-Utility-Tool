"""Integration tests for expanded Image Engine capabilities (WEBP->JPG, TIFF, watermark, filters, GIF)."""

from __future__ import annotations

import hashlib
import io

from fastapi.testclient import TestClient
from PIL import Image

from app.core.constants import ErrorCode, JobStatus, SESSION_HEADER_NAME
from app.workers.worker import JobExecutionRunner
from tests.fixtures.builders import (
    make_jpg_bytes,
    make_png_bytes,
    make_transparent_png_bytes,
    make_webp_bytes,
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

    resp = client.post("/api/v1/jobs", json=payload, headers={SESSION_HEADER_NAME: token})
    assert resp.status_code == 201, resp.text
    job_id = resp.json()["data"]["job_id"]
    assert runner.process_next_job("expansion-img-worker") is not None

    status_resp = client.get(f"/api/v1/jobs/{job_id}", headers={SESSION_HEADER_NAME: token})
    assert status_resp.status_code == 200
    job = status_resp.json()["data"]
    assert job["status"] == JobStatus.COMPLETED.value, job
    dl_resp = client.get(f"/api/v1/downloads/{job['output_file_id']}", headers={SESSION_HEADER_NAME: token})
    assert dl_resp.status_code == 200
    return job, dl_resp.content


def _make_tiff_bytes(width: int = 48, height: int = 36) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color=(90, 140, 210)).save(buf, format="TIFF", compression="tiff_deflate")
    return buf.getvalue()


def test_expanded_image_conversions_filters_watermark_and_gif(
    client: TestClient,
    runner: JobExecutionRunner,
) -> None:
    container = client.app.state.container

    # 1. WEBP (alpha) -> JPG with custom background
    webp = make_webp_bytes(40, 30, alpha=True)
    up_webp, token = _upload(client, "logo alpha.webp", webp, "image/webp")
    assert "webp_to_jpg" in {op["operation"] for op in up_webp["available_operations"]}

    j_w2j, jpg_out = _run_job(
        client,
        runner,
        token=token,
        file_id=up_webp["file"]["file_id"],
        operation="webp_to_jpg",
        parameters={"quality": 85, "background_color": "#112233"},
    )
    assert j_w2j["output_format"] == "jpg"
    with Image.open(io.BytesIO(jpg_out)) as im:
        assert im.format == "JPEG"
        assert im.size == (40, 30)
        assert im.getpixel((0, 0))[2] > im.getpixel((0, 0))[0]

    # 2. TIFF upload + TIFF -> PNG + TIFF -> JPG + resize
    tiff_bytes = _make_tiff_bytes(48, 36)
    up_tiff, _ = _upload(client, "scan page.tiff", tiff_bytes, "image/tiff", token=token)
    assert up_tiff["file"]["detected_format"] == "tiff"
    assert up_tiff["file"]["is_supported"] is True
    tiff_ops = {op["operation"] for op in up_tiff["available_operations"]}
    assert {"tiff_to_png", "tiff_to_jpg", "image_resize", "image_watermark", "image_filter"}.issubset(tiff_ops)

    j_t2p, t_png = _run_job(client, runner, token=token, file_id=up_tiff["file"]["file_id"], operation="tiff_to_png")
    assert j_t2p["output_format"] == "png"
    with Image.open(io.BytesIO(t_png)) as im:
        assert im.format == "PNG"
        assert im.size == (48, 36)

    j_t2j, t_jpg = _run_job(client, runner, token=token, file_id=up_tiff["file"]["file_id"], operation="tiff_to_jpg")
    assert j_t2j["output_format"] == "jpg"
    with Image.open(io.BytesIO(t_jpg)) as im:
        assert im.format == "JPEG"
        assert im.size == (48, 36)

    # 3. image_watermark (tile + center)
    png_solid = make_png_bytes(160, 120, (40, 80, 160))
    up_png, _ = _upload(client, "photo.png", png_solid, "image/png", token=token)
    png_id = up_png["file"]["file_id"]

    j_wm, wm_out = _run_job(
        client,
        runner,
        token=token,
        file_id=png_id,
        operation="image_watermark",
        parameters={"text": "SAMPLE", "position": "tile", "opacity": 0.5, "font_size": 24, "color": "#FFFFFF"},
    )
    assert j_wm["output_format"] == "png"
    assert hashlib.sha256(wm_out).hexdigest() != hashlib.sha256(png_solid).hexdigest()
    with Image.open(io.BytesIO(wm_out)) as im:
        assert im.size == (160, 120)

    # 4. image_filter preserving alpha transparency on RGBA PNG
    alpha_png = make_transparent_png_bytes(80, 60)
    up_alpha, _ = _upload(client, "badge.png", alpha_png, "image/png", token=token)
    j_flt, flt_out = _run_job(
        client,
        runner,
        token=token,
        file_id=up_alpha["file"]["file_id"],
        operation="image_filter",
        parameters={"preset": "sepia", "brightness": 1.1, "contrast": 1.2},
    )
    assert j_flt["output_format"] == "png"
    with Image.open(io.BytesIO(flt_out)) as im:
        assert im.size == (80, 60)
        assert im.mode == "RGBA"
        assert im.getpixel((0, 0))[3] == 0
        assert im.getpixel((40, 30))[3] == 255

    # 5. images_to_gif (multi-input across formats) & single-image rejection
    jpg = make_jpg_bytes(120, 90)
    up_jpg, _ = _upload(client, "frame2.jpg", jpg, "image/jpeg", token=token)

    bad_single = client.post(
        "/api/v1/jobs",
        json={"input_file_id": png_id, "operation": "images_to_gif"},
        headers={SESSION_HEADER_NAME: token},
    )
    assert bad_single.status_code == 422
    assert bad_single.json()["error"]["code"] == ErrorCode.INVALID_PARAMETERS.value

    j_gif, gif_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=png_id,
        operation="images_to_gif",
        additional_file_ids=[up_jpg["file"]["file_id"], up_webp["file"]["file_id"]],
        parameters={"frame_duration_ms": 200, "loop_count": 2, "max_width": 160},
    )
    assert j_gif["output_format"] == "gif"
    assert j_gif["output_metadata"]["frame_count"] == 3
    with Image.open(io.BytesIO(gif_bytes)) as gif_im:
        assert gif_im.format == "GIF"
        assert getattr(gif_im, "n_frames", 1) == 3

    # 6. Deferred features remain blocked at API level
    for deferred_op in ("image_remove_background", "image_upscale"):
        r_def = client.post(
            "/api/v1/jobs",
            json={"input_file_id": png_id, "operation": deferred_op},
            headers={SESSION_HEADER_NAME: token},
        )
        assert r_def.status_code == 422
        assert r_def.json()["error"]["code"] == ErrorCode.UNSUPPORTED_CONVERSION.value

    assert [p for p in container.storage.tmp_dir.iterdir() if p.is_dir()] == []
