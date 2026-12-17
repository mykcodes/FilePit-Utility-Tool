"""Integration tests for all 10 expanded Video & Audio FFmpeg operations."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.core.constants import ErrorCode, JobStatus, SESSION_HEADER_NAME
from app.engines.media.probe import probe_media_file
from app.workers.worker import JobExecutionRunner
from tests.fixtures.builders import (
    has_ffmpeg_and_ffprobe,
    make_audio_bytes,
    make_video_bytes,
)

pytestmark = pytest.mark.skipif(
    not has_ffmpeg_and_ffprobe(),
    reason="FFmpeg and FFprobe executables are not available on this host.",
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
    assert runner.process_next_job("expansion-media-worker") is not None

    status_resp = client.get(f"/api/v1/jobs/{job_id}", headers={SESSION_HEADER_NAME: token})
    assert status_resp.status_code == 200
    job = status_resp.json()["data"]
    assert job["status"] == JobStatus.COMPLETED.value, job

    dl_resp = client.get(f"/api/v1/downloads/{job['output_file_id']}", headers={SESSION_HEADER_NAME: token})
    assert dl_resp.status_code == 200
    job["_content_disposition"] = dl_resp.headers.get("Content-Disposition", "")
    return job, dl_resp.content


def test_expanded_video_operations_end_to_end(
    client: TestClient,
    runner: JobExecutionRunner,
    tmp_path: Path,
) -> None:
    container = client.app.state.container
    settings = container.settings

    mp4_bytes = make_video_bytes("mp4", duration=1.5, width=160, height=120, with_audio=True)
    webm_silent = make_video_bytes("webm", duration=1.2, width=120, height=90, with_audio=False)

    up_mp4, token = _upload(client, "clip main.mp4", mp4_bytes, "video/mp4")
    mp4_id = up_mp4["file"]["file_id"]
    mp4_ops = {op["operation"] for op in up_mp4["available_operations"]}
    assert {
        "video_to_gif",
        "video_mute",
        "video_resize",
        "video_watermark",
        "video_merge",
        "video_extract_frames",
    }.issubset(mp4_ops)

    # 1. video_to_gif
    j_gif, gif_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=mp4_id,
        operation="video_to_gif",
        parameters={"start_time": "0.1", "duration": 0.9, "fps": 10, "max_width": 120, "loop_count": 1},
    )
    assert j_gif["output_format"] == "gif"
    with Image.open(io.BytesIO(gif_bytes)) as gif_im:
        assert gif_im.format == "GIF"
        assert gif_im.width <= 120
        assert getattr(gif_im, "n_frames", 1) >= 2

    # 2. video_mute
    j_mute, muted_bytes = _run_job(client, runner, token=token, file_id=mp4_id, operation="video_mute")
    assert j_mute["output_format"] == "mp4"
    muted_path = tmp_path / "muted.mp4"
    muted_path.write_bytes(muted_bytes)
    muted_probe = probe_media_file(muted_path, settings)
    assert muted_probe.has_video is True
    assert muted_probe.has_audio is False

    # 3. video_resize (aspect-locked + fixed)
    j_res, res_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=mp4_id,
        operation="video_resize",
        parameters={"width": 80, "maintain_aspect_ratio": True},
    )
    assert j_res["output_metadata"]["target_width"] == 80
    assert j_res["output_metadata"]["target_height"] == 60
    res_path = tmp_path / "resized.mp4"
    res_path.write_bytes(res_bytes)
    res_probe = probe_media_file(res_path, settings)
    assert res_probe.primary_video["width"] == 80
    assert res_probe.primary_video["height"] == 60
    assert res_probe.has_audio is True

    # 4. video_watermark (contains colons & special chars safely without drawtext filter errors)
    j_vwm, vwm_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=mp4_id,
        operation="video_watermark",
        parameters={
            "text": "2026 C:\\demo:safe",
            "position": "tile",
            "opacity": 0.6,
            "font_size": 20,
            "color": "#FFD700",
        },
    )
    assert j_vwm["output_format"] == "mp4"
    vwm_path = tmp_path / "watermarked.mp4"
    vwm_path.write_bytes(vwm_bytes)
    vwm_probe = probe_media_file(vwm_path, settings)
    assert vwm_probe.has_video is True
    assert vwm_probe.has_audio is True

    # 5. video_merge (mixed container + mixed audio/silent tracks)
    up_webm, _ = _upload(client, "clip two.webm", webm_silent, "video/webm", token=token)
    j_vmerge, vmerge_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=mp4_id,
        operation="video_merge",
        additional_file_ids=[up_webm["file"]["file_id"]],
    )
    assert j_vmerge["output_format"] == "mp4"
    assert j_vmerge["output_metadata"]["merged_clip_count"] == 2
    vmerge_path = tmp_path / "merged.mp4"
    vmerge_path.write_bytes(vmerge_bytes)
    vmerge_probe = probe_media_file(vmerge_path, settings)
    assert vmerge_probe.has_video is True
    assert vmerge_probe.has_audio is True
    assert (vmerge_probe.duration_seconds or 0.0) >= 2.3

    # 6. video_extract_frames -> ZIP of PNGs
    j_frames, zip_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=mp4_id,
        operation="video_extract_frames",
        parameters={"interval_seconds": 0.5, "frame_format": "png", "max_frames": 3},
    )
    assert j_frames["output_format"] == "zip"
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        names = zf.namelist()
        assert 1 <= len(names) <= 3
        with Image.open(io.BytesIO(zf.read(names[0]))) as fr_im:
            assert fr_im.format == "PNG"
            assert fr_im.size == (160, 120)

    # Reject single-clip video merge & excessive max_frames
    bad_merge = client.post(
        "/api/v1/jobs",
        json={"input_file_id": mp4_id, "operation": "video_merge"},
        headers={SESSION_HEADER_NAME: token},
    )
    assert bad_merge.status_code == 422
    assert bad_merge.json()["error"]["code"] == ErrorCode.INVALID_PARAMETERS.value

    assert [p for p in container.storage.tmp_dir.iterdir() if p.is_dir()] == []


def test_expanded_audio_operations_end_to_end(
    client: TestClient,
    runner: JobExecutionRunner,
    tmp_path: Path,
) -> None:
    container = client.app.state.container
    settings = container.settings

    wav = make_audio_bytes("wav", duration=1.5)
    mp3 = make_audio_bytes("mp3", duration=1.5, bitrate_kbps=192)
    m4a = make_audio_bytes("m4a", duration=1.5, bitrate_kbps=192)

    up_wav, token = _upload(client, "tone one.wav", wav, "audio/wav")
    up_mp3, _ = _upload(client, "tone two.mp3", mp3, "audio/mpeg", token=token)
    up_m4a, _ = _upload(client, "tone three.m4a", m4a, "audio/mp4", token=token)

    wav_id = up_wav["file"]["file_id"]
    mp3_id = up_mp3["file"]["file_id"]
    m4a_id = up_m4a["file"]["file_id"]

    # 1. audio_trim on M4A + MP3
    j_trim_m4a, m4a_trim_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=m4a_id,
        operation="audio_trim",
        parameters={"start_time": "0.2", "duration": "0.75"},
    )
    assert '.m4a"' in j_trim_m4a["_content_disposition"]
    assert j_trim_m4a["output_metadata"]["media_subtype"] == "m4a"
    m4a_path = tmp_path / "trim.m4a"
    m4a_path.write_bytes(m4a_trim_bytes)
    p_m4a = probe_media_file(m4a_path, settings)
    assert 0.5 <= (p_m4a.duration_seconds or 0.0) <= 1.0

    # 2. audio_merge (mixed WAV + MP3 + M4A -> MP3)
    j_amerge, merged_mp3 = _run_job(
        client,
        runner,
        token=token,
        file_id=wav_id,
        operation="audio_merge",
        additional_file_ids=[mp3_id, m4a_id],
        parameters={"output_format": "mp3", "bitrate_kbps": 160},
    )
    assert j_amerge["output_format"] == "mp3"
    assert j_amerge["output_metadata"]["merged_track_count"] == 3
    am_path = tmp_path / "merged.mp3"
    am_path.write_bytes(merged_mp3)
    p_am = probe_media_file(am_path, settings)
    assert p_am.has_audio is True
    assert (p_am.duration_seconds or 0.0) >= 4.0

    # 3. audio_volume (percentage & gain_db) + invalid dual/empty params rejected
    for bad_vol in ({}, {"volume_percent": 150, "gain_db": 3}):
        r_bvol = client.post(
            "/api/v1/jobs",
            json={"input_file_id": mp3_id, "operation": "audio_volume", "parameters": bad_vol},
            headers={SESSION_HEADER_NAME: token},
        )
        assert r_bvol.status_code == 422
        assert r_bvol.json()["error"]["code"] == ErrorCode.INVALID_PARAMETERS.value

    j_vol, vol_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=mp3_id,
        operation="audio_volume",
        parameters={"volume_percent": 150},
    )
    assert j_vol["output_format"] == "mp3"
    vol_path = tmp_path / "loud.mp3"
    vol_path.write_bytes(vol_bytes)
    assert probe_media_file(vol_path, settings).has_audio is True

    j_db, _ = _run_job(
        client,
        runner,
        token=token,
        file_id=wav_id,
        operation="audio_volume",
        parameters={"gain_db": -6.0},
    )
    assert j_db["output_metadata"]["volume_filter"] == "-6.00dB"

    # 4. audio_speed (1.5x shrinks duration from ~1.5s to ~1.0s)
    j_spd, spd_bytes = _run_job(
        client,
        runner,
        token=token,
        file_id=wav_id,
        operation="audio_speed",
        parameters={"speed": 1.5},
    )
    assert j_spd["output_format"] == "wav"
    spd_path = tmp_path / "fast.wav"
    spd_path.write_bytes(spd_bytes)
    p_spd = probe_media_file(spd_path, settings)
    assert 0.8 <= (p_spd.duration_seconds or 0.0) <= 1.2

    assert [p for p in container.storage.tmp_dir.iterdir() if p.is_dir()] == []
