"""Security and resource-limit tests for Phase 3 Media Processing Engine."""

from __future__ import annotations

import hashlib
import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.core.constants import ErrorCode, SESSION_HEADER_NAME
from app.core.exceptions import StorageAppError
from app.engines.media.operations import MediaOperations
from app.main import create_app
from app.services.file_detection import FileDetectionService
from tests.fixtures.builders import (
    has_ffmpeg_and_ffprobe,
    make_audio_bytes,
    make_unknown_codec_wav_bytes,
    make_video_bytes,
    make_zero_duration_wav_bytes,
)

pytestmark = pytest.mark.skipif(
    not has_ffmpeg_and_ffprobe(),
    reason="FFmpeg/FFprobe binaries are required for Media security tests.",
)


def test_rejects_corrupt_zero_duration_and_unsupported_codec_media(client: TestClient) -> None:
    # Corrupt truncated MP4 container
    res_corrupt = client.post(
        "/api/v1/uploads",
        files={
            "file": (
                "broken.mp4",
                io.BytesIO(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"),
                "video/mp4",
            )
        },
    )
    assert res_corrupt.status_code == 400
    assert res_corrupt.json()["error"]["code"] == ErrorCode.CORRUPTED_FILE.value

    # Zero-duration WAV
    res_zero = client.post(
        "/api/v1/uploads",
        files={"file": ("zero.wav", io.BytesIO(make_zero_duration_wav_bytes()), "audio/wav")},
    )
    assert res_zero.status_code == 400
    assert res_zero.json()["error"]["code"] == ErrorCode.CORRUPTED_FILE.value

    # Unsupported codec inside WAV container (wFormatTag = 0x9999)
    res_bad_codec = client.post(
        "/api/v1/uploads",
        files={"file": ("unsupported.wav", io.BytesIO(make_unknown_codec_wav_bytes()), "audio/wav")},
    )
    assert res_bad_codec.status_code == 400
    assert res_bad_codec.json()["error"]["code"] == ErrorCode.UNSUPPORTED_FORMAT.value


def test_enforces_duration_dimension_bitrate_timestamp_and_path_isolation_controls(
    tmp_path: Path,
    test_settings: Settings,
) -> None:
    # 1. Enforces max_media_duration_seconds
    dur_settings = test_settings.model_copy(
        update={
            "storage_dir": tmp_path / "dur_storage",
            "database_url": f"sqlite:///{(tmp_path / 'dur.db').as_posix()}",
            "max_media_duration_seconds": 1,
        }
    )
    app_dur = create_app(dur_settings)
    with TestClient(app_dur) as c_dur:
        long_audio = make_audio_bytes("wav", duration=2.0)
        r_long = c_dur.post("/api/v1/uploads", files={"file": ("long.wav", io.BytesIO(long_audio), "audio/wav")})
        assert r_long.status_code == 413
        assert r_long.json()["error"]["code"] == ErrorCode.FILE_TOO_LARGE.value

    # 2. Enforces max_media_dimension
    dim_settings = test_settings.model_copy(
        update={
            "storage_dir": tmp_path / "dim_storage",
            "database_url": f"sqlite:///{(tmp_path / 'dim.db').as_posix()}",
            "max_media_dimension": 100,
        }
    )
    app_dim = create_app(dim_settings)
    with TestClient(app_dim) as c_dim:
        wide_mp4 = make_video_bytes("mp4", duration=1.0, width=160, height=120)
        r_wide = c_dim.post("/api/v1/uploads", files={"file": ("wide.mp4", io.BytesIO(wide_mp4), "video/mp4")})
        assert r_wide.status_code == 413
        assert r_wide.json()["error"]["code"] == ErrorCode.FILE_TOO_LARGE.value

    # 3. Normal settings: check excessive bitrate, invalid timestamps, planned stubs, shell-safe filenames, and immutability
    main_settings = test_settings.model_copy(
        update={
            "storage_dir": tmp_path / "sec_storage",
            "database_url": f"sqlite:///{(tmp_path / 'sec.db').as_posix()}",
        }
    )
    app_sec = create_app(main_settings)
    with TestClient(app_sec) as c_sec:
        mp4 = make_video_bytes("mp4", duration=1.5, width=160, height=120)
        orig_sha = hashlib.sha256(mp4).hexdigest()
        up = c_sec.post(
            "/api/v1/uploads",
            files={"file": ("clip; calc & echo.mp4", io.BytesIO(mp4), "video/mp4")},
        )
        assert up.status_code == 201, up.text
        data = up.json()["data"]
        token = data["session_token"]
        file_id = data["file"]["file_id"]
        assert data["file"]["original_filename"] == "clip; calc & echo.mp4"

        # Excessive video bitrate
        r_br = c_sec.post(
            "/api/v1/jobs",
            json={
                "input_file_id": file_id,
                "operation": "video_compress",
                "parameters": {"target_bitrate_kbps": main_settings.max_video_bitrate_kbps + 5000},
            },
            headers={SESSION_HEADER_NAME: token},
        )
        assert r_br.status_code == 422
        assert r_br.json()["error"]["code"] == ErrorCode.INVALID_PARAMETERS.value

        # Invalid trim timestamps (negative, past duration, end <= start)
        for bad_trim in (
            {"start_time": "-1", "duration": "0.5"},
            {"start_time": "0.5", "end_time": "10.0"},
            {"start_time": "1.0", "end_time": "0.5"},
            {"start_time": "0;calc", "duration": "0.5"},
        ):
            r_trim = c_sec.post(
                "/api/v1/jobs",
                json={"input_file_id": file_id, "operation": "video_trim", "parameters": bad_trim},
                headers={SESSION_HEADER_NAME: token},
            )
            assert r_trim.status_code == 422
            assert r_trim.json()["error"]["code"] == ErrorCode.INVALID_PARAMETERS.value

        # Invalid thumbnail timestamp
        r_thumb = c_sec.post(
            "/api/v1/jobs",
            json={"input_file_id": file_id, "operation": "video_thumbnail", "parameters": {"timestamp_seconds": "5.0"}},
            headers={SESSION_HEADER_NAME: token},
        )
        assert r_thumb.status_code == 422

        # video_to_gif rejects excessive duration/fps bounds
        r_bad_gif = c_sec.post(
            "/api/v1/jobs",
            json={"input_file_id": file_id, "operation": "video_to_gif", "parameters": {"duration": 999}},
            headers={SESSION_HEADER_NAME: token},
        )
        assert r_bad_gif.status_code == 422
        assert r_bad_gif.json()["error"]["code"] == ErrorCode.INVALID_PARAMETERS.value

        # Unimplemented/unknown media operations cannot be queued
        r_unimpl = c_sec.post(
            "/api/v1/jobs",
            json={"input_file_id": file_id, "operation": "video_ai_upscale"},
            headers={SESSION_HEADER_NAME: token},
        )
        assert r_unimpl.status_code == 422
        assert r_unimpl.json()["error"]["code"] == ErrorCode.UNSUPPORTED_CONVERSION.value

        # Original upload remains byte-for-byte immutable and untouched
        dl = c_sec.get(f"/api/v1/downloads/{file_id}", headers={SESSION_HEADER_NAME: token})
        assert dl.status_code == 200
        assert hashlib.sha256(dl.content).hexdigest() == orig_sha

    # 4. Path containment blocks reading inputs outside isolated workdir (never accepts URLs/arbitrary paths)
    ops = MediaOperations(main_settings)
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(make_video_bytes("mp4", duration=1.0))
    isolated = tmp_path / "isolated_workdir"
    isolated.mkdir()
    with pytest.raises(StorageAppError):
        ops._ensure_workdir_input(outside, isolated)

    # Confirm FileDetectionService strips filename & never exposes paths in metadata
    meta = FileDetectionService(main_settings).detect(outside, "check.mp4").metadata
    assert "outside" not in str(meta).lower()
    assert str(tmp_path).lower() not in str(meta).lower()
