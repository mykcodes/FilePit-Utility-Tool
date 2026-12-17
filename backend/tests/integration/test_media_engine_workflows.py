"""End-to-end API + worker integration tests for all Phase 3 Media Engine operations."""

from __future__ import annotations

import concurrent.futures
import io
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import Settings
from app.core.constants import JobStatus, SESSION_HEADER_NAME
from app.database.repositories.job_repo import JobRepository
from app.engines.media.probe import probe_media_file
from app.workers.worker import JobExecutionRunner
from tests.fixtures.builders import (
    has_ffmpeg_and_ffprobe,
    make_audio_bytes,
    make_video_bytes,
)

pytestmark = pytest.mark.skipif(
    not has_ffmpeg_and_ffprobe(),
    reason="FFmpeg/FFprobe binaries are required for live Media Engine integration workflows.",
)


def _upload_file(
    client: TestClient,
    *,
    filename: str,
    content: bytes,
    mime: str,
    token: str | None = None,
) -> tuple[dict, str]:
    headers = {SESSION_HEADER_NAME: token} if token else {}
    resp = client.post(
        "/api/v1/uploads",
        files={"file": (filename, io.BytesIO(content), mime)},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()["data"]
    return data, data["session_token"]


def _run_job_and_download(
    client: TestClient,
    runner: JobExecutionRunner,
    *,
    token: str,
    input_file_id: str,
    operation: str,
    parameters: dict | None = None,
) -> tuple[dict, bytes]:
    job_resp = client.post(
        "/api/v1/jobs",
        json={
            "input_file_id": input_file_id,
            "additional_file_ids": [],
            "operation": operation,
            "parameters": parameters or {},
        },
        headers={SESSION_HEADER_NAME: token},
    )
    assert job_resp.status_code == 201, job_resp.text
    job_id = job_resp.json()["data"]["job_id"]

    processed = runner.process_next_job("media-integration-worker")
    assert processed is not None and processed.id == job_id

    status_resp = client.get(f"/api/v1/jobs/{job_id}", headers={SESSION_HEADER_NAME: token})
    assert status_resp.status_code == 200
    job_data = status_resp.json()["data"]
    assert job_data["status"] == JobStatus.COMPLETED.value, job_data
    assert job_data["output_file_id"]

    dl_resp = client.get(job_data["download_url"], headers={SESSION_HEADER_NAME: token})
    assert dl_resp.status_code == 200, dl_resp.text
    return job_data, dl_resp.content


def test_video_conversions_trim_audio_extract_thumbnail_and_metadata(
    tmp_path: Path,
    client: TestClient,
    runner: JobExecutionRunner,
    test_settings: Settings,
) -> None:
    mp4_bytes = make_video_bytes("mp4", duration=2.0, width=160, height=120, with_audio=True)
    up_mp4, token = _upload_file(
        client,
        filename="Vidéo Témoignage 2026.mp4",
        content=mp4_bytes,
        mime="video/mp4",
    )
    mp4_id = up_mp4["file"]["file_id"]
    assert up_mp4["file"]["detected_format"] == "mp4"
    assert up_mp4["file"]["metadata"]["has_video"] is True
    assert up_mp4["file"]["metadata"]["has_audio"] is True

    avail_ops = {op["operation"] for op in up_mp4["available_operations"]}
    assert {
        "mp4_to_webm",
        "video_compress",
        "video_trim",
        "video_to_mp3",
        "video_thumbnail",
        "video_metadata",
    }.issubset(avail_ops)

    # 1. MP4 -> WebM
    webm_job, webm_bytes = _run_job_and_download(
        client,
        runner,
        token=token,
        input_file_id=mp4_id,
        operation="mp4_to_webm",
        parameters={"crf": 34, "audio_bitrate_kbps": 96},
    )
    assert webm_job["output_format"] == "webm"
    webm_probe_file = tmp_path / "out.webm"
    webm_probe_file.write_bytes(webm_bytes)
    webm_probe = probe_media_file(webm_probe_file, test_settings)
    assert "webm" in webm_probe.container_format.lower()
    assert webm_probe.has_video and webm_probe.has_audio
    assert webm_probe.primary_video["width"] == 160

    # 2. MOV -> MP4
    mov_bytes = make_video_bytes("mov", duration=1.5, width=160, height=120, with_audio=True)
    up_mov, _ = _upload_file(client, filename="camera clip.mov", content=mov_bytes, mime="video/quicktime", token=token)
    mov_job, conv_mp4_bytes = _run_job_and_download(
        client,
        runner,
        token=token,
        input_file_id=up_mov["file"]["file_id"],
        operation="mov_to_mp4",
    )
    assert mov_job["output_format"] == "mp4"
    conv_mp4 = tmp_path / "from_mov.mp4"
    conv_mp4.write_bytes(conv_mp4_bytes)
    conv_probe = probe_media_file(conv_mp4, test_settings)
    assert conv_probe.has_video and conv_probe.has_audio
    assert conv_probe.primary_video["codec_name"] == "h264"

    # 3. Video Trim (using start_time + duration)
    trim_job, trimmed_bytes = _run_job_and_download(
        client,
        runner,
        token=token,
        input_file_id=mp4_id,
        operation="video_trim",
        parameters={"start_time": "0.3", "duration": "0.8"},
    )
    trim_file = tmp_path / "trimmed.mp4"
    trim_file.write_bytes(trimmed_bytes)
    trim_probe = probe_media_file(trim_file, test_settings)
    assert 0.5 <= (trim_probe.duration_seconds or 0.0) <= 1.2
    assert trim_job["output_metadata"]["trim_start_seconds"] == 0.3

    # 4. Audio Extraction (Video -> MP3)
    ext_job, mp3_bytes = _run_job_and_download(
        client,
        runner,
        token=token,
        input_file_id=mp4_id,
        operation="video_to_mp3",
        parameters={"bitrate_kbps": 128},
    )
    assert ext_job["output_format"] == "mp3"
    ext_file = tmp_path / "extracted.mp3"
    ext_file.write_bytes(mp3_bytes)
    ext_probe = probe_media_file(ext_file, test_settings)
    assert ext_probe.has_audio and not ext_probe.has_video
    assert ext_probe.primary_audio["codec_name"] == "mp3"

    # 5. Thumbnail Extraction (JPG and PNG)
    thumb_jpg_job, jpg_bytes = _run_job_and_download(
        client,
        runner,
        token=token,
        input_file_id=mp4_id,
        operation="video_thumbnail",
        parameters={"timestamp_seconds": "0.5", "output_format": "jpg", "quality": 88},
    )
    assert thumb_jpg_job["output_format"] == "jpg"
    with Image.open(io.BytesIO(jpg_bytes)) as img_j:
        assert img_j.format == "JPEG"
        assert img_j.size == (160, 120)

    thumb_png_job, png_bytes = _run_job_and_download(
        client,
        runner,
        token=token,
        input_file_id=mp4_id,
        operation="video_thumbnail",
        parameters={"timestamp_seconds": "0.5", "output_format": "png"},
    )
    assert thumb_png_job["output_format"] == "png"
    with Image.open(io.BytesIO(png_bytes)) as img_p:
        assert img_p.format == "PNG"
        assert img_p.size == (160, 120)

    # 6. Video Metadata JSON (path-free)
    meta_job, meta_bytes = _run_job_and_download(
        client,
        runner,
        token=token,
        input_file_id=mp4_id,
        operation="video_metadata",
    )
    meta_report = json.loads(meta_bytes.decode("utf-8"))
    assert meta_report["filename"] == "Vidéo Témoignage 2026.mp4"
    assert meta_report["width"] == 160
    assert meta_report["height"] == 120
    assert meta_report["video_codec"] == "h264"
    assert meta_report["audio_codec"] == "aac"
    assert len(meta_report["audio_streams"]) == 1
    assert "storage" not in json.dumps(meta_report).lower()
    assert meta_job["output_metadata"]["width"] == 160

    # 7. Silent video hides video_to_mp3 dynamically & converts to WebM without audio
    silent_bytes = make_video_bytes("mp4", duration=1.0, width=128, height=96, with_audio=False)
    up_silent, _ = _upload_file(client, filename="silent.mp4", content=silent_bytes, mime="video/mp4", token=token)
    silent_avail = {op["operation"] for op in up_silent["available_operations"]}
    silent_unavail = {op["operation"] for op in up_silent["unavailable_operations"]}
    assert "video_to_mp3" not in silent_avail
    assert "video_to_mp3" in silent_unavail

    silent_webm_job, _ = _run_job_and_download(
        client,
        runner,
        token=token,
        input_file_id=up_silent["file"]["file_id"],
        operation="mp4_to_webm",
    )
    assert silent_webm_job["output_metadata"]["has_audio"] is False


def test_video_compression_profiles_and_audio_workflows(
    tmp_path: Path,
    client: TestClient,
    runner: JobExecutionRunner,
    test_settings: Settings,
) -> None:
    # Noisy high-bitrate MP4 compresses visibly with high compression profile + scaling
    noisy_mp4 = make_video_bytes("mp4", duration=1.5, width=320, height=240, with_audio=True, high_noise_bitrate=True)
    up_noisy, token = _upload_file(client, filename="noisy sample.mp4", content=noisy_mp4, mime="video/mp4")
    vcomp_job, vcomp_bytes = _run_job_and_download(
        client,
        runner,
        token=token,
        input_file_id=up_noisy["file"]["file_id"],
        operation="video_compress",
        parameters={"profile": "high", "max_width": 160, "preserve_audio": False},
    )
    assert vcomp_job["output_metadata"]["width"] == 160
    assert vcomp_job["output_metadata"]["audio_preserved"] is False
    assert vcomp_job["output_metadata"]["lossy_compression"] is True
    assert len(vcomp_bytes) < len(noisy_mp4)

    # Low compression profile on already compact video preserves original if re-encoding bloats size
    compact_mp4 = make_video_bytes("mp4", duration=1.0, width=160, height=120, with_audio=True)
    up_compact, _ = _upload_file(client, filename="compact.mp4", content=compact_mp4, mime="video/mp4", token=token)
    nop_job, nop_bytes = _run_job_and_download(
        client,
        runner,
        token=token,
        input_file_id=up_compact["file"]["file_id"],
        operation="video_compress",
        parameters={"profile": "low", "preserve_audio": True},
    )
    if nop_job["output_metadata"]["preserved_original"]:
        assert nop_bytes == compact_mp4

    # Audio conversions: WAV -> MP3, MP3 -> WAV, M4A -> MP3
    wav_bytes = make_audio_bytes("wav", duration=1.5, sample_rate=44100, channels=2)
    up_wav, _ = _upload_file(client, filename="studio take.wav", content=wav_bytes, mime="audio/wav", token=token)
    w2m_job, mp3_out = _run_job_and_download(
        client,
        runner,
        token=token,
        input_file_id=up_wav["file"]["file_id"],
        operation="wav_to_mp3",
        parameters={"bitrate_kbps": 192},
    )
    assert w2m_job["output_format"] == "mp3"
    assert w2m_job["output_metadata"]["sample_rate"] == 44100
    assert w2m_job["output_metadata"]["channels"] == 2

    mp3_bytes_320 = make_audio_bytes("mp3", duration=2.0, bitrate_kbps=320, sample_rate=44100, channels=2)
    up_mp3, _ = _upload_file(client, filename="Track One.mp3", content=mp3_bytes_320, mime="audio/mpeg", token=token)
    m2w_job, wav_out = _run_job_and_download(
        client,
        runner,
        token=token,
        input_file_id=up_mp3["file"]["file_id"],
        operation="mp3_to_wav",
    )
    assert m2w_job["output_format"] == "wav"
    assert len(wav_out) > len(mp3_bytes_320)

    m4a_bytes = make_audio_bytes("m4a", duration=1.5, bitrate_kbps=192, sample_rate=44100, channels=2)
    up_m4a, _ = _upload_file(client, filename="Café Voice Note.m4a", content=m4a_bytes, mime="audio/x-m4a", token=token)
    assert up_m4a["file"]["detected_format"] == "aac"
    m4a_job, m4a_mp3 = _run_job_and_download(
        client,
        runner,
        token=token,
        input_file_id=up_m4a["file"]["file_id"],
        operation="m4a_to_mp3",
    )
    assert m4a_job["output_format"] == "mp3"
    assert len(m4a_mp3) > 100

    # Audio compress reduces 320k MP3 -> 96k preserving 44100 Hz & 2 channels
    acomp_job, acomp_bytes = _run_job_and_download(
        client,
        runner,
        token=token,
        input_file_id=up_mp3["file"]["file_id"],
        operation="audio_compress",
        parameters={"quality": "high", "bitrate_kbps": 96},
    )
    assert acomp_job["output_metadata"]["sample_rate"] == 44100
    assert acomp_job["output_metadata"]["channels"] == 2
    assert len(acomp_bytes) < len(mp3_bytes_320)

    # Anti-degradation: requesting 256k on 96k MP3 preserves original bytes
    mp3_96 = make_audio_bytes("mp3", duration=1.5, bitrate_kbps=96, sample_rate=44100, channels=1)
    up_mp3_96, _ = _upload_file(client, filename="low_src.mp3", content=mp3_96, mime="audio/mpeg", token=token)
    anti_job, anti_bytes = _run_job_and_download(
        client,
        runner,
        token=token,
        input_file_id=up_mp3_96["file"]["file_id"],
        operation="audio_compress",
        parameters={"bitrate_kbps": 256},
    )
    assert anti_job["output_metadata"]["preserved_original"] is True
    assert anti_bytes == mp3_96

    # Audio metadata inspection
    ameta_job, ameta_bytes = _run_job_and_download(
        client,
        runner,
        token=token,
        input_file_id=up_wav["file"]["file_id"],
        operation="audio_metadata",
    )
    areport = json.loads(ameta_bytes.decode("utf-8"))
    assert areport["codec"] == "pcm_s16le"
    assert areport["audio_codec"] == "pcm_s16le"
    assert areport["sample_rate"] == 44100
    assert areport["channels"] == 2
    assert areport["channel_layout"] == "stereo"
    assert "storage" not in json.dumps(areport).lower()
    assert ameta_job["output_metadata"]["channels"] == 2


def test_media_batch_concurrent_jobs_cancellation_and_cleanup(
    client: TestClient,
    runner: JobExecutionRunner,
    test_settings: Settings,
) -> None:
    mp4 = make_video_bytes("mp4", duration=1.5, with_audio=True)
    wav = make_audio_bytes("wav", duration=1.5)
    up_v, token = _upload_file(client, filename="batch_clip.mp4", content=mp4, mime="video/mp4")
    up_a, _ = _upload_file(client, filename="batch_audio.wav", content=wav, mime="audio/wav", token=token)

    batch_resp = client.post(
        "/api/v1/jobs/batch",
        json={
            "jobs": [
                {"input_file_id": up_v["file"]["file_id"], "operation": "video_thumbnail", "parameters": {"output_format": "png"}},
                {"input_file_id": up_v["file"]["file_id"], "operation": "video_to_mp3", "parameters": {"bitrate_kbps": 128}},
                {"input_file_id": up_a["file"]["file_id"], "operation": "wav_to_mp3", "parameters": {"bitrate_kbps": 128}},
            ]
        },
        headers={SESSION_HEADER_NAME: token},
    )
    assert batch_resp.status_code == 201, batch_resp.text
    job_ids = [j["job_id"] for j in batch_resp.json()["data"]["jobs"]]
    assert len(job_ids) == 3

    # Claim and execute jobs concurrently via thread pool to prove workdir isolation & SQLite concurrency
    session_factory = client.app.state.container.session_factory
    claimed_ids: list[str] = []
    with session_factory() as db:
        repo = JobRepository(db)
        for idx in range(3):
            claimed = repo.claim_next_queued_job(f"concurrent-worker-{idx}")
            assert claimed is not None
            claimed_ids.append(claimed.id)

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(runner.execute_claimed_job, claimed_ids))
    assert all(res is not None and res.status == JobStatus.COMPLETED.value for res in results)

    for jid in job_ids:
        st = client.get(f"/api/v1/jobs/{jid}", headers={SESSION_HEADER_NAME: token})
        assert st.status_code == 200
        assert st.json()["data"]["status"] == JobStatus.COMPLETED.value

    # Queued job cancellation lifecycle
    cancel_create = client.post(
        "/api/v1/jobs",
        json={"input_file_id": up_v["file"]["file_id"], "operation": "mp4_to_webm"},
        headers={SESSION_HEADER_NAME: token},
    )
    assert cancel_create.status_code == 201
    cancel_id = cancel_create.json()["data"]["job_id"]
    cancel_resp = client.post(f"/api/v1/jobs/{cancel_id}/cancel", headers={SESSION_HEADER_NAME: token})
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["data"]["status"] == JobStatus.CANCELLED.value

    # Verify all temporary isolated workdirs cleaned up completely
    tmp_dir = test_settings.temp_work_dir
    if tmp_dir.exists():
        assert list(tmp_dir.iterdir()) == []
