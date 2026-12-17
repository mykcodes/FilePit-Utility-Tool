"""Security and adversarial input tests for Image Processing Engine."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.core.constants import SESSION_HEADER_NAME
from app.main import create_app
from app.utils.file_hash import compute_sha256_bytes
from app.workers.worker import JobExecutionRunner
from tests.fixtures.builders import (
    make_bmp_bytes,
    make_decompression_bomb_png_bytes,
    make_pdf_bytes,
    make_png_bytes,
)


def _upload(client: TestClient, name: str, data: bytes, mime: str, token: str | None = None):
    headers = {SESSION_HEADER_NAME: token} if token else {}
    return client.post("/api/v1/uploads", files={"file": (name, data, mime)}, headers=headers)


def test_image_decompression_bomb_dimension_limit_and_corrupt_rejection(tmp_path: Path) -> None:
    strict_settings = Settings(
        app_env="test",
        database_url=f"sqlite:///{(tmp_path / 'sec_img.db').as_posix()}",
        storage_dir=tmp_path / "sec_store",
        max_image_pixels=500_000,
        max_image_dimension=1000,
        rate_limit_enabled=False,
        session_secret_key="img-sec-test-key-32-chars-minimum",
        log_level="WARNING",
    )
    app = create_app(settings=strict_settings)
    with TestClient(app) as sec_client:
        # 1. Decompression bomb PNG (25000x25000 declared in tiny stream) -> rejected safely
        bomb = make_decompression_bomb_png_bytes(25000, 25000)
        r_bomb = _upload(sec_client, "bomb.png", bomb, "image/png")
        assert r_bomb.status_code in {400, 413}
        assert r_bomb.json()["error"]["code"] in {"CORRUPTED_FILE", "FILE_TOO_LARGE"}

        # 2. Valid image exceeding max_image_dimension -> 413 FILE_TOO_LARGE
        too_wide = make_png_bytes(1200, 100)
        r_wide = _upload(sec_client, "wide.png", too_wide, "image/png")
        assert r_wide.status_code == 413
        assert r_wide.json()["error"]["code"] == "FILE_TOO_LARGE"

        # 3. Corrupt JPEG/PNG/HEIC payloads -> 400 CORRUPTED_FILE
        for fname, payload, mime in (
            ("bad.png", b"\x89PNG\r\n\x1a\ncorrupt", "image/png"),
            ("bad.jpg", b"\xff\xd8\xff\xe0corrupt-jpeg", "image/jpeg"),
            ("bad.heic", b"\x00\x00\x00\x18ftypheiccorrupt", "image/heic"),
        ):
            r_bad = _upload(sec_client, fname, payload, mime)
            assert r_bad.status_code == 400, (fname, r_bad.text)
            assert r_bad.json()["error"]["code"] == "CORRUPTED_FILE"

        # 4. Extension & MIME spoofing
        r_ext = _upload(sec_client, "fake.jpg", make_png_bytes(32, 32), "image/jpeg")
        assert r_ext.status_code == 400
        assert r_ext.json()["error"]["code"] == "EXTENSION_MISMATCH"

        r_mime = _upload(sec_client, "real.png", make_png_bytes(32, 32), "image/jpeg")
        assert r_mime.status_code == 400
        assert r_mime.json()["error"]["code"] == "MIME_MISMATCH"

        r_pdf_as_png = _upload(sec_client, "doc.png", make_pdf_bytes(["not an image"]), "image/png")
        assert r_pdf_as_png.status_code == 400
        assert r_pdf_as_png.json()["error"]["code"] == "EXTENSION_MISMATCH"

        # Ensure temp directory was completely cleaned after all rejections
        assert [p for p in strict_settings.temp_work_dir.iterdir() if p.is_dir()] == []


def test_image_invalid_parameters_unsupported_formats_and_original_immutability(
    client: TestClient,
    runner: JobExecutionRunner,
) -> None:
    # 1. Unsupported BMP format detected cleanly, job submission rejected
    r_bmp = _upload(client, "legacy.bmp", make_bmp_bytes(), "image/bmp")
    assert r_bmp.status_code == 201
    bmp_data = r_bmp.json()["data"]
    token = bmp_data["session_token"]
    assert bmp_data["file"]["is_supported"] is False
    assert bmp_data["available_operations"] == []

    bad_bmp_job = client.post(
        "/api/v1/jobs",
        json={"input_file_id": bmp_data["file"]["file_id"], "operation": "image_resize", "parameters": {"scale_percent": 50}},
        headers={SESSION_HEADER_NAME: token},
    )
    assert bad_bmp_job.status_code == 422

    # 2. Valid PNG for invalid parameter bounds & original immutability checks
    png_bytes = make_png_bytes(100, 80)
    png_sha = compute_sha256_bytes(png_bytes)
    up_png = _upload(client, "source.png", png_bytes, "image/png", token=token).json()["data"]
    png_id = up_png["file"]["file_id"]

    invalid_cases = [
        ("image_crop", {"left": 50, "top": 10, "right": 50, "bottom": 40}),   # left == right
        ("image_crop", {"left": -1, "top": 0, "right": 20, "bottom": 20}),    # negative coord
        ("image_crop", {"left": 0, "top": 0, "right": 150, "bottom": 50}),    # exceeds width
        ("image_resize", {"width": 0}),                                        # zero dimension
        ("image_resize", {"scale_percent": 2000}),                             # > 1000%
        ("image_resize", {"width": 50, "scale_percent": 50}),                  # conflicting params
        ("image_rotate", {"angle": 0}),                                        # zero rotation
        ("image_rotate", {"angle": 400}),                                      # out of range
        ("image_flip", {"direction": "diagonal"}),                             # invalid flip direction
        ("png_to_jpg", {"background_color": "invalid-hex"}),                   # invalid color
        ("png_to_jpg", {"quality": 0}),                                        # invalid quality
    ]
    for op_name, params in invalid_cases:
        res = client.post(
            "/api/v1/jobs",
            json={"input_file_id": png_id, "operation": op_name, "parameters": params},
            headers={SESSION_HEADER_NAME: token},
        )
        assert res.status_code == 422, (op_name, params, res.text)
        assert res.json()["error"]["code"] == "INVALID_PARAMETERS"

    # 3. Cross-session isolation on image files
    other = _upload(client, "other.png", make_png_bytes(20, 20), "image/png").json()["data"]
    other_token = other["session_token"]
    assert client.post(
        "/api/v1/jobs",
        json={"input_file_id": png_id, "operation": "png_to_jpg"},
        headers={SESSION_HEADER_NAME: other_token},
    ).status_code == 403

    # 4. Run destructive-style edit (crop) and verify original uploaded file bytes remain untouched
    j_crop = client.post(
        "/api/v1/jobs",
        json={"input_file_id": png_id, "operation": "image_crop", "parameters": {"left": 10, "top": 10, "right": 60, "bottom": 50}},
        headers={SESSION_HEADER_NAME: token},
    )
    assert j_crop.status_code == 201
    runner.process_next_job("sec-img-worker")
    orig_dl = client.get(f"/api/v1/downloads/{png_id}", headers={SESSION_HEADER_NAME: token})
    assert orig_dl.status_code == 200
    assert compute_sha256_bytes(orig_dl.content) == png_sha
