"""Unit tests for MediaProcessingEngine timestamps, parameter validation, process termination, and missing binary handling."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from app.config import Settings
from app.core.exceptions import (
    InvalidParametersError,
    MissingDependencyError,
    ProcessingError,
    ProcessingTimeoutError,
    UnsupportedConversionError,
)
from app.engines.media.engine import MediaProcessingEngine
from app.engines.media.operations import MediaOperations
from app.engines.media.probe import parse_media_timestamp
from tests.fixtures.builders import has_ffmpeg_and_ffprobe, make_video_bytes


def test_parse_media_timestamp_valid_and_invalid() -> None:
    assert parse_media_timestamp(0) == 0.0
    assert parse_media_timestamp("1.25") == 1.25
    assert parse_media_timestamp("02:15.5") == 135.5
    assert parse_media_timestamp("01:02:03.250") == 3723.25

    for bad in (-1, -0.1, True, None, "", "abc", "01:75", "1:2:3:4", "nan", "inf"):
        with pytest.raises(InvalidParametersError):
            parse_media_timestamp(bad, field_name="start_time")


def test_media_parameter_validation_and_bounds(test_settings: Settings) -> None:
    engine = MediaProcessingEngine(test_settings)

    gif_defaults = engine.validate_parameters("video_to_gif", {})
    assert gif_defaults == {
        "start_time": 0.0,
        "duration": None,
        "fps": 10,
        "max_width": 480,
        "loop_count": 0,
    }

    with pytest.raises(UnsupportedConversionError):
        engine.validate_parameters("video_ai_upscale", {})

    # Trim validation
    valid_trim = engine.validate_parameters(
        "video_trim",
        {"start_time": "0.2", "duration": "0.8"},
        input_metadata={"duration_seconds": 2.0},
    )
    assert valid_trim == {"start_time": 0.2, "end_time": None, "duration": 0.8}

    with pytest.raises(InvalidParametersError):
        engine.validate_parameters("video_trim", {"start_time": "0"})  # neither end_time nor duration
    with pytest.raises(InvalidParametersError):
        engine.validate_parameters("video_trim", {"start_time": "0", "end_time": "1", "duration": "1"})
    with pytest.raises(InvalidParametersError):
        engine.validate_parameters(
            "video_trim",
            {"start_time": "1.5", "end_time": "1.0"},
            input_metadata={"duration_seconds": 2.0},
        )
    with pytest.raises(InvalidParametersError):
        engine.validate_parameters(
            "video_trim",
            {"start_time": "0.5", "end_time": "5.0"},
            input_metadata={"duration_seconds": 2.0},
        )

    # Thumbnail format & bounds
    thumb = engine.validate_parameters(
        "video_thumbnail",
        {"timestamp_seconds": "0.5", "output_format": "png", "quality": 85},
        input_metadata={"duration_seconds": 2.0},
    )
    assert thumb["output_format"] == "png"
    with pytest.raises(InvalidParametersError):
        engine.validate_parameters(
            "video_thumbnail",
            {"timestamp_seconds": "2.0"},
            input_metadata={"duration_seconds": 2.0},
        )
    with pytest.raises(InvalidParametersError):
        engine.validate_parameters("video_thumbnail", {"timestamp_seconds": 0, "output_format": "bmp"})

    # Audio extraction silent video check
    with pytest.raises(InvalidParametersError):
        engine.validate_parameters("video_to_mp3", {}, input_metadata={"has_audio": False})

    # Bitrate / dimensions limits
    with pytest.raises(InvalidParametersError):
        engine.validate_parameters("video_compress", {"profile": "ultra"})
    with pytest.raises(InvalidParametersError):
        engine.validate_parameters("video_compress", {"target_bitrate_kbps": test_settings.max_video_bitrate_kbps + 1})
    with pytest.raises(InvalidParametersError):
        engine.validate_parameters("mp3_to_wav", {"sample_rate": 12345})
    with pytest.raises(InvalidParametersError):
        engine.validate_parameters("audio_compress", {"bitrate_kbps": 999})


def test_ffmpeg_missing_dependency_error_and_partial_probe_status(
    tmp_path: Path,
    test_settings: Settings,
    monkeypatch,
) -> None:
    monkeypatch.setattr("app.engines.media.discovery.shutil.which", lambda _cmd: None)
    monkeypatch.setattr("app.engines.media.discovery._iter_windows_registry_path_dirs", lambda: [])
    monkeypatch.setattr("app.engines.media.discovery._discover_windows_registry_app_path", lambda _e, _n: None)
    monkeypatch.setattr("app.engines.media.discovery._common_binary_locations", lambda _base: ())

    ops = MediaOperations(test_settings.model_copy(update={"ffmpeg_path": None, "ffprobe_path": None}))
    sample = tmp_path / "sample.mp4"
    sample.write_bytes(b"placeholder")
    with pytest.raises(MissingDependencyError):
        ops.convert_video(
            input_path=sample,
            workdir=tmp_path,
            original_name="sample.mp4",
            target_format="webm",
        )


def test_media_subprocess_timeout_and_cancellation_terminate_process_and_cleanup(
    tmp_path: Path,
    test_settings: Settings,
) -> None:
    if not has_ffmpeg_and_ffprobe():
        pytest.skip("FFmpeg/FFprobe binaries are unavailable.")

    clip = tmp_path / "clip.mp4"
    clip.write_bytes(make_video_bytes("mp4", duration=2.5))
    out_target = tmp_path / "out_cancelled.mp4"

    # Cancellation immediately terminates live FFmpeg process and cleans partial output
    ops_cancel = MediaOperations(test_settings)
    with pytest.raises(ProcessingError) as exc_cancel:
        ops_cancel.compress_video(
            input_path=clip,
            workdir=tmp_path,
            original_name="clip.mp4",
            source_format="mp4",
            cancel_check=lambda: True,
        )
    assert "cancelled" in exc_cancel.value.message.lower()
    assert not out_target.exists()
    assert not (tmp_path / "_compress_attempt.mp4").exists()

    # Real FFmpeg subprocess spawn cancelled mid-flight cleanly terminates child process & removes partial file
    checks = {"n": 0}

    def _cancel_after_spawn() -> bool:
        checks["n"] += 1
        return checks["n"] >= 2

    with pytest.raises(ProcessingError) as exc_live_cancel:
        ops_cancel.convert_video(
            input_path=clip,
            workdir=tmp_path,
            original_name="live_cancel.mp4",
            target_format="webm",
            cancel_check=_cancel_after_spawn,
        )
    assert "cancelled" in exc_live_cancel.value.message.lower()
    assert not (tmp_path / "live_cancel.webm").exists()

    # Subprocess timeout terminates slow live FFmpeg command cleanly
    class _FakeSlowProc:
        pid = 999999
        returncode = 1

        def __init__(self) -> None:
            import io

            self.stdout = io.BytesIO(b"")
            self.stderr = io.BytesIO(b"")
            self.terminated = False

        def poll(self):
            return None if not self.terminated else 1

        def terminate(self):
            self.terminated = True

        def kill(self):
            self.terminated = True

        def wait(self, timeout=None):
            self.terminated = True
            return 1

    fake_proc = _FakeSlowProc()
    short_settings = test_settings.model_construct(**{**test_settings.model_dump(), "processing_timeout_seconds": 0.15})
    ops_timeout = MediaOperations(short_settings)
    original_popen = subprocess.Popen
    try:
        subprocess.Popen = lambda *args, **kwargs: fake_proc  # type: ignore[assignment]
        with pytest.raises(ProcessingTimeoutError):
            ops_timeout._run_ffmpeg(
                ffmpeg_exe=Path("ffmpeg"),
                workdir=tmp_path,
                input_path=clip,
                output_path=out_target,
                output_flags=[],
            )
        assert fake_proc.terminated is True
        assert not out_target.exists()
    finally:
        subprocess.Popen = original_popen
