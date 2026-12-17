"""FFmpeg/FFprobe media conversions, compression, trimming, audio/thumbnail extraction, and metadata."""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from app.config import Settings
from app.core.exceptions import (
    InvalidParametersError,
    MissingDependencyError,
    ProcessingError,
    ProcessingTimeoutError,
)
from app.core.security import ensure_within_directory
from app.engines.images.operations import parse_rgb_background, render_text_watermark_layer
from app.engines.media.discovery import (
    discover_ffmpeg,
    discover_ffprobe,
    popen_subprocess_kwargs,
    terminate_process_tree,
)
from app.engines.media.probe import MediaProbeResult, parse_media_timestamp, probe_media_file
from app.engines.media.validation import validate_media_output
from app.utils.naming import build_output_filename

logger = logging.getLogger(__name__)

_MAX_STDERR_BYTES = 64 * 1024

_VIDEO_PROFILES: dict[str, dict[str, int]] = {
    "low": {"h264_crf": 22, "vp9_crf": 28, "audio_kbps": 192},
    "medium": {"h264_crf": 28, "vp9_crf": 34, "audio_kbps": 128},
    "high": {"h264_crf": 34, "vp9_crf": 42, "audio_kbps": 96},
}

_AUDIO_QUALITY_KBPS: dict[str, int] = {
    "low": 192,
    "medium": 128,
    "high": 96,
}

_MP3_VALID_SAMPLE_RATES = frozenset({8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000})


def _drain_stderr(stream: Any, chunks: list[bytes]) -> None:
    total = 0
    try:
        while True:
            chunk = stream.read(4096)
            if not chunk:
                break
            if total < _MAX_STDERR_BYTES:
                keep = chunk[: _MAX_STDERR_BYTES - total]
                chunks.append(keep)
                total += len(keep)
    except Exception:
        pass


def _drain_progress_stdout(
    stream: Any,
    duration_us: int,
    progress_cb: Callable[[int, str], None],
    label: str,
) -> None:
    last_pct = 15
    last_emit = time.monotonic()
    try:
        while True:
            raw_line = stream.readline()
            if not raw_line:
                break
            line = raw_line.decode("utf-8", errors="ignore").strip()
            if line.startswith("out_time_us=") and duration_us > 0:
                val_str = line.split("=", 1)[1].strip()
                if val_str.isdigit():
                    out_us = int(val_str)
                    ratio = min(max(out_us / duration_us, 0.0), 1.0)
                    pct = 15 + int(ratio * 70)
                    now = time.monotonic()
                    if pct >= last_pct + 5 or (now - last_emit >= 0.75 and pct > last_pct):
                        last_pct = pct
                        last_emit = now
                        progress_cb(pct, label)
    except Exception:
        pass


def _video_codec_args(
    *,
    container_format: str,
    crf_h264: int = 23,
    crf_vp9: int = 32,
    audio_kbps: int = 128,
    has_audio: bool = True,
    preserve_audio: bool = True,
    target_bitrate_kbps: int | None = None,
    vf_filters: list[str] | None = None,
    source_width: int | None = None,
    source_height: int | None = None,
) -> list[str]:
    """Build container-compatible FFmpeg encoder flags preserving resolution unless filters specify scaling."""
    args: list[str] = []
    filters = list(vf_filters or [])

    # Ensure even width/height for yuv420p compatibility only if an odd dimension exists and no scale already produced even
    if not filters and source_width and source_height and (source_width % 2 != 0 or source_height % 2 != 0):
        filters.append("pad=ceil(iw/2)*2:ceil(ih/2)*2")

    if filters:
        args.extend(["-vf", ",".join(filters)])

    fmt = container_format.lower()
    if fmt == "webm":
        args.extend(["-c:v", "libvpx-vp9", "-crf", str(crf_vp9)])
        if target_bitrate_kbps is not None:
            args.extend([
                "-b:v", f"{target_bitrate_kbps}k",
                "-maxrate", f"{target_bitrate_kbps}k",
                "-bufsize", f"{target_bitrate_kbps * 2}k",
            ])
        else:
            args.extend(["-b:v", "0"])
        args.extend(["-deadline", "realtime", "-cpu-used", "4", "-row-mt", "1", "-pix_fmt", "yuv420p"])
        if has_audio and preserve_audio:
            args.extend(["-c:a", "libopus", "-b:a", f"{audio_kbps}k"])
        else:
            args.append("-an")
        return args

    # MP4 / MOV / MKV -> H.264 + AAC
    args.extend(["-c:v", "libx264", "-crf", str(crf_h264), "-preset", "fast", "-pix_fmt", "yuv420p"])
    if target_bitrate_kbps is not None:
        args.extend([
            "-maxrate", f"{target_bitrate_kbps}k",
            "-bufsize", f"{target_bitrate_kbps * 2}k",
        ])
    if fmt in {"mp4", "mov"}:
        args.extend(["-movflags", "+faststart"])

    if has_audio and preserve_audio:
        args.extend(["-c:a", "aac", "-b:a", f"{audio_kbps}k"])
    else:
        args.append("-an")
    return args


def _resolve_trim_window(
    start_time: float,
    end_time: float | None,
    duration: float | None,
    total_dur: float,
) -> tuple[float, float]:
    """Validate and resolve (effective_duration, effective_end) for video/audio trim."""
    if start_time < 0 or start_time >= total_dur:
        raise InvalidParametersError(
            f"Trim start_time ({start_time}s) must be >= 0 and less than media duration ({total_dur:.2f}s)."
        )
    if end_time is not None and duration is not None:
        raise InvalidParametersError("Provide either 'end_time' or 'duration', not both.")
    if end_time is None and duration is None:
        raise InvalidParametersError("Specify either 'end_time' or 'duration' for trimming.")

    if end_time is not None:
        if end_time <= start_time:
            raise InvalidParametersError("Trim 'end_time' must be greater than 'start_time'.")
        if end_time > total_dur + 0.05:
            raise InvalidParametersError(
                f"Trim end_time ({end_time}s) exceeds media duration ({total_dur:.2f}s)."
            )
        eff_end = min(end_time, total_dur)
        eff_duration = eff_end - start_time
    else:
        assert duration is not None
        if duration <= 0:
            raise InvalidParametersError("Trim 'duration' must be > 0.")
        if start_time + duration > total_dur + 0.05:
            raise InvalidParametersError(
                f"Trim window ({start_time}s + {duration}s) exceeds media duration ({total_dur:.2f}s)."
            )
        eff_duration = min(duration, max(0.0, total_dur - start_time))
        eff_end = start_time + eff_duration

    if eff_duration < 0.05:
        raise InvalidParametersError("Trimmed segment duration must be at least 0.05 seconds.")
    return eff_duration, eff_end


def _detect_is_m4a(input_path: Path, source_format: str, probe: MediaProbeResult) -> bool:
    return source_format == "aac" and (
        input_path.suffix.lower() == ".m4a"
        or any(tok in probe.container_format.lower() for tok in ("m4a", "mp4", "mov"))
    )


def _audio_encode_flags(
    *,
    target_format: str,
    is_m4a: bool,
    src_rate: int | None,
    src_channels: int | None,
    bitrate_kbps: int = 192,
) -> list[str]:
    """Build FFmpeg audio encoder flags for MP3, WAV, M4A, or ADTS AAC."""
    flags: list[str] = []
    if target_format == "mp3":
        flags.extend(["-c:a", "libmp3lame", "-b:a", f"{bitrate_kbps}k"])
        if src_rate and src_rate in _MP3_VALID_SAMPLE_RATES:
            flags.extend(["-ar", str(src_rate)])
        if src_channels:
            flags.extend(["-ac", str(min(src_channels, 2))])
        return flags
    if target_format == "wav":
        flags.extend(["-c:a", "pcm_s16le"])
        if src_rate:
            flags.extend(["-ar", str(src_rate)])
        if src_channels:
            flags.extend(["-ac", str(src_channels)])
        return flags
    if target_format == "aac":
        flags.extend(["-c:a", "aac", "-b:a", f"{bitrate_kbps}k"])
        if is_m4a:
            flags.extend(["-movflags", "+faststart"])
        else:
            flags.extend(["-f", "adts"])
        if src_rate:
            flags.extend(["-ar", str(src_rate)])
        if src_channels:
            flags.extend(["-ac", str(src_channels)])
        return flags
    raise InvalidParametersError(f"Unsupported audio target format '{target_format}'.")


class MediaOperations:
    """Thread-safe, sandboxed FFmpeg/FFprobe media operations inside isolated job directories."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def _require_binaries(self) -> tuple[Path, Path]:
        ffmpeg_exe = discover_ffmpeg(self._settings)
        ffprobe_exe = discover_ffprobe(self._settings)
        if ffmpeg_exe is None or ffprobe_exe is None:
            raise MissingDependencyError(
                "Both FFmpeg and FFprobe executables are required for media processing.",
                details={"missing_dependency": "ffmpeg"},
            )
        return ffmpeg_exe, ffprobe_exe

    @staticmethod
    def _ensure_workdir_input(input_path: Path, workdir: Path) -> Path:
        if not input_path.is_file():
            raise ProcessingError("Input media file does not exist.")
        return ensure_within_directory(workdir, input_path)

    def _run_ffmpeg(
        self,
        *,
        ffmpeg_exe: Path,
        workdir: Path,
        input_path: Path,
        output_path: Path,
        input_flags: list[str] | None = None,
        extra_inputs: list[tuple[list[str], Path]] | None = None,
        output_flags: list[str] | None = None,
        expected_duration_seconds: float | None = None,
        progress_callback: Callable[[int, str], None] = lambda _pct, _msg: None,
        progress_label: str = "Processing media",
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> None:
        safe_in = self._ensure_workdir_input(input_path, workdir)
        safe_out = ensure_within_directory(workdir, output_path)
        timeout = self._settings.processing_timeout_seconds

        cmd: list[str] = [
            str(ffmpeg_exe),
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-protocol_whitelist",
            "file",
            "-progress",
            "pipe:1",
            "-y",
            *(input_flags or []),
            "-i",
            str(safe_in),
        ]
        for extra_flags, extra_path in (extra_inputs or []):
            safe_extra = self._ensure_workdir_input(extra_path, workdir)
            cmd.extend(extra_flags)
            cmd.extend(["-i", str(safe_extra)])
        cmd.extend([*(output_flags or []), str(safe_out)])

        try:
            proc = subprocess.Popen(
                cmd,
                shell=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=str(workdir),
                **popen_subprocess_kwargs(),
            )
        except OSError as exc:
            logger.error("Failed to invoke FFmpeg subprocess: %s", exc)
            raise ProcessingError("Unable to launch FFmpeg media processor.") from exc

        duration_us = int((expected_duration_seconds or 0.0) * 1_000_000)
        stderr_chunks: list[bytes] = []
        t_out = threading.Thread(
            target=_drain_progress_stdout,
            args=(proc.stdout, duration_us, progress_callback, progress_label),
            daemon=True,
        )
        t_err = threading.Thread(target=_drain_stderr, args=(proc.stderr, stderr_chunks), daemon=True)
        t_out.start()
        t_err.start()

        deadline = time.monotonic() + timeout
        try:
            while proc.poll() is None:
                if cancel_check():
                    terminate_process_tree(proc)
                    safe_out.unlink(missing_ok=True)
                    raise ProcessingError("Media processing job was cancelled by user request.")
                if time.monotonic() >= deadline:
                    terminate_process_tree(proc)
                    safe_out.unlink(missing_ok=True)
                    logger.warning("FFmpeg timed out after %ss", timeout)
                    raise ProcessingTimeoutError(
                        f"Media processing exceeded the {timeout}-second execution timeout."
                    )
                time.sleep(0.1)
        finally:
            if proc.poll() is None:
                terminate_process_tree(proc)
            t_out.join(timeout=1.5)
            t_err.join(timeout=1.5)

        if proc.returncode != 0:
            safe_out.unlink(missing_ok=True)
            stderr_msg = b"".join(stderr_chunks).decode("utf-8", errors="replace").strip()[:300]
            logger.error("FFmpeg failed rc=%s detail=%s", proc.returncode, stderr_msg)
            raise ProcessingError(
                "FFmpeg failed while processing this media file.",
                details={"exit_code": proc.returncode},
            )

    def _probe_safe(
        self,
        path: Path,
        ffprobe_exe: Path,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> MediaProbeResult:
        probe = probe_media_file(path, self._settings, ffprobe_exe=ffprobe_exe, cancel_check=cancel_check)
        if probe.duration_seconds is None or probe.duration_seconds <= 0:
            raise InvalidParametersError("Input media has zero duration or unreadable timestamps.")
        return probe

    # ------------------------------------------------------------------ #
    # Video Operations
    # ------------------------------------------------------------------ #

    def convert_video(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        target_format: str,
        crf: int = 26,
        audio_bitrate_kbps: int = 128,
        progress_callback: Callable[[int, str], None] = lambda _p, _m: None,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        ffmpeg_exe, ffprobe_exe = self._require_binaries()
        probe = self._probe_safe(input_path, ffprobe_exe, cancel_check)
        if not probe.has_video:
            raise InvalidParametersError("Input file does not contain a valid video stream.")

        pv = probe.primary_video or {}
        out_name = build_output_filename(original_name, target_format)
        out_path = workdir / out_name

        flags = _video_codec_args(
            container_format=target_format,
            crf_h264=crf,
            crf_vp9=crf,
            audio_kbps=audio_bitrate_kbps,
            has_audio=probe.has_audio,
            preserve_audio=True,
            source_width=pv.get("width"),
            source_height=pv.get("height"),
        )
        self._run_ffmpeg(
            ffmpeg_exe=ffmpeg_exe,
            workdir=workdir,
            input_path=input_path,
            output_path=out_path,
            output_flags=flags,
            expected_duration_seconds=probe.duration_seconds,
            progress_callback=progress_callback,
            progress_label=f"Converting video to {target_format.upper()}",
            cancel_check=cancel_check,
        )
        meta = validate_media_output(
            out_path,
            target_format,
            self._settings,
            expect_video=True,
            expect_audio=probe.has_audio,
        )
        meta["original_size_bytes"] = input_path.stat().st_size
        return out_path, meta

    def compress_video(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        source_format: str,
        profile: str = "medium",
        target_bitrate_kbps: int | None = None,
        max_width: int | None = None,
        max_height: int | None = None,
        preserve_audio: bool = True,
        progress_callback: Callable[[int, str], None] = lambda _p, _m: None,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        ffmpeg_exe, ffprobe_exe = self._require_binaries()
        probe = self._probe_safe(input_path, ffprobe_exe, cancel_check)
        if not probe.has_video:
            raise InvalidParametersError("Input file does not contain a valid video stream.")

        prof_cfg = _VIDEO_PROFILES[profile]
        pv = probe.primary_video or {}
        orig_w = pv.get("width") or 0
        orig_h = pv.get("height") or 0
        original_size = input_path.stat().st_size

        vf_filters: list[str] = []
        scaled_dims: tuple[int, int] | None = None
        if max_width is not None or max_height is not None:
            cap_w = max_width if max_width is not None else orig_w
            cap_h = max_height if max_height is not None else orig_h
            scale = min(1.0, cap_w / max(orig_w, 1), cap_h / max(orig_h, 1))
            if scale < 1.0:
                new_w = max(2, int((orig_w * scale) // 2) * 2)
                new_h = max(2, int((orig_h * scale) // 2) * 2)
                if new_w < orig_w or new_h < orig_h:
                    vf_filters.append(f"scale={new_w}:{new_h}")
                    scaled_dims = (new_w, new_h)

        attempt_path = workdir / f"_compress_attempt.{source_format}"
        out_name = build_output_filename(original_name, source_format, suffix="_compressed")
        out_path = workdir / out_name

        flags = _video_codec_args(
            container_format=source_format,
            crf_h264=prof_cfg["h264_crf"],
            crf_vp9=prof_cfg["vp9_crf"],
            audio_kbps=prof_cfg["audio_kbps"],
            has_audio=probe.has_audio,
            preserve_audio=preserve_audio,
            target_bitrate_kbps=target_bitrate_kbps,
            vf_filters=vf_filters,
            source_width=orig_w,
            source_height=orig_h,
        )
        self._run_ffmpeg(
            ffmpeg_exe=ffmpeg_exe,
            workdir=workdir,
            input_path=input_path,
            output_path=attempt_path,
            output_flags=flags,
            expected_duration_seconds=probe.duration_seconds,
            progress_callback=progress_callback,
            progress_label=f"Compressing video ({profile} profile)",
            cancel_check=cancel_check,
        )

        attempted_size = attempt_path.stat().st_size
        preserved_original = False
        explicit_modification = bool(scaled_dims is not None or (not preserve_audio and probe.has_audio))

        if attempted_size >= original_size and not explicit_modification:
            # Avoid delivering larger lossy re-encoded output when original is already more compact
            shutil.copyfile(input_path, out_path)
            attempt_path.unlink(missing_ok=True)
            preserved_original = True
        else:
            attempt_path.replace(out_path)

        val_meta = validate_media_output(
            out_path,
            source_format,
            self._settings,
            expect_video=True,
            expect_audio=(probe.has_audio and preserve_audio) if not preserved_original else probe.has_audio,
        )
        final_size = out_path.stat().st_size
        reduction_bytes = original_size - final_size
        reduction_pct = round((reduction_bytes / original_size) * 100.0, 2) if original_size > 0 else 0.0
        val_meta.update({
            "profile": profile,
            "original_size_bytes": original_size,
            "attempted_compressed_size_bytes": attempted_size,
            "output_size_bytes": final_size,
            "size_reduction_bytes": reduction_bytes,
            "reduction_percent": reduction_pct,
            "preserved_original": preserved_original,
            "audio_preserved": bool(probe.has_audio and (preserve_audio or preserved_original)),
            "lossy_compression": True,
        })
        if preserved_original:
            val_meta["note"] = (
                "Lossy re-encoding increased or matched original file size; "
                "original video bytes were preserved to avoid quality loss and bloat."
            )
        return out_path, val_meta

    def trim_video(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        source_format: str,
        start_time: float = 0.0,
        end_time: float | None = None,
        duration: float | None = None,
        progress_callback: Callable[[int, str], None] = lambda _p, _m: None,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        ffmpeg_exe, ffprobe_exe = self._require_binaries()
        probe = self._probe_safe(input_path, ffprobe_exe, cancel_check)
        if not probe.has_video:
            raise InvalidParametersError("Input file does not contain a valid video stream.")

        total_dur = probe.duration_seconds or 0.0
        eff_duration, eff_end = _resolve_trim_window(start_time, end_time, duration, total_dur)

        pv = probe.primary_video or {}
        out_name = build_output_filename(original_name, source_format, suffix="_trimmed")
        out_path = workdir / out_name

        codec_flags = _video_codec_args(
            container_format=source_format,
            crf_h264=22,
            crf_vp9=30,
            audio_kbps=160,
            has_audio=probe.has_audio,
            preserve_audio=True,
            source_width=pv.get("width"),
            source_height=pv.get("height"),
        )
        # Accurate decode-after-seek ensures clean keyframes and non-empty clips for arbitrary timestamps
        output_flags = [
            "-ss", f"{start_time:.3f}",
            "-t", f"{eff_duration:.3f}",
            *codec_flags,
        ]
        self._run_ffmpeg(
            ffmpeg_exe=ffmpeg_exe,
            workdir=workdir,
            input_path=input_path,
            output_path=out_path,
            output_flags=output_flags,
            expected_duration_seconds=eff_duration,
            progress_callback=progress_callback,
            progress_label="Trimming video segment",
            cancel_check=cancel_check,
        )
        meta = validate_media_output(
            out_path,
            source_format,
            self._settings,
            expect_video=True,
            expect_audio=probe.has_audio,
        )
        meta.update({
            "trim_start_seconds": round(start_time, 3),
            "trim_end_seconds": round(eff_end, 3),
            "requested_duration_seconds": round(eff_duration, 3),
            "original_duration_seconds": total_dur,
        })
        return out_path, meta

    def extract_audio_to_mp3(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        bitrate_kbps: int = 192,
        progress_callback: Callable[[int, str], None] = lambda _p, _m: None,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        ffmpeg_exe, ffprobe_exe = self._require_binaries()
        probe = self._probe_safe(input_path, ffprobe_exe, cancel_check)
        if not probe.has_video:
            raise InvalidParametersError("Input file does not contain a valid video stream.")
        if not probe.has_audio:
            raise InvalidParametersError("Input video does not contain an audio stream to extract.")

        out_name = build_output_filename(original_name, "mp3")
        out_path = workdir / out_name
        flags = ["-vn", "-c:a", "libmp3lame", "-b:a", f"{bitrate_kbps}k"]
        pa = probe.primary_audio or {}
        if pa.get("sample_rate") and pa["sample_rate"] in _MP3_VALID_SAMPLE_RATES:
            flags.extend(["-ar", str(pa["sample_rate"])])

        self._run_ffmpeg(
            ffmpeg_exe=ffmpeg_exe,
            workdir=workdir,
            input_path=input_path,
            output_path=out_path,
            output_flags=flags,
            expected_duration_seconds=probe.duration_seconds,
            progress_callback=progress_callback,
            progress_label="Extracting MP3 audio track",
            cancel_check=cancel_check,
        )
        meta = validate_media_output(out_path, "mp3", self._settings, expect_video=False, expect_audio=True)
        meta["target_bitrate_kbps"] = bitrate_kbps
        return out_path, meta

    def extract_thumbnail(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        timestamp_seconds: float = 0.0,
        output_format: str = "jpg",
        quality: int = 90,
        progress_callback: Callable[[int, str], None] = lambda _p, _m: None,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        ffmpeg_exe, ffprobe_exe = self._require_binaries()
        probe = self._probe_safe(input_path, ffprobe_exe, cancel_check)
        if not probe.has_video:
            raise InvalidParametersError("Input file does not contain a valid video stream.")

        total_dur = probe.duration_seconds or 0.0
        if timestamp_seconds < 0 or timestamp_seconds >= total_dur:
            raise InvalidParametersError(
                f"Thumbnail timestamp ({timestamp_seconds}s) must be >= 0 and strictly less than video duration ({total_dur:.2f}s)."
            )

        target_fmt = output_format.lower().strip()
        if target_fmt not in {"jpg", "png"}:
            raise InvalidParametersError("Parameter 'output_format' must be 'jpg' or 'png'.")

        out_name = build_output_filename(original_name, target_fmt, suffix="_thumb")
        out_path = workdir / out_name

        # Clamp seek slightly inside end to guarantee a decodable frame exists
        safe_ts = min(timestamp_seconds, max(0.0, total_dur - 0.05))
        output_flags = ["-ss", f"{safe_ts:.3f}", "-frames:v", "1"]
        if target_fmt == "jpg":
            qscale = max(1, min(31, round(31 - ((quality - 1) / 99.0) * 30)))
            output_flags.extend(["-c:v", "mjpeg", "-q:v", str(qscale), "-f", "image2"])
        else:
            output_flags.extend(["-c:v", "png", "-f", "image2"])

        self._run_ffmpeg(
            ffmpeg_exe=ffmpeg_exe,
            workdir=workdir,
            input_path=input_path,
            output_path=out_path,
            output_flags=output_flags,
            expected_duration_seconds=None,
            progress_callback=progress_callback,
            progress_label="Extracting video frame thumbnail",
            cancel_check=cancel_check,
        )
        meta = validate_media_output(out_path, target_fmt, self._settings)
        meta["timestamp_seconds"] = round(timestamp_seconds, 3)
        meta["video_duration_seconds"] = total_dur
        return out_path, meta

    def inspect_media_metadata(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        expect_video: bool,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        _, ffprobe_exe = self._require_binaries()
        probe = self._probe_safe(input_path, ffprobe_exe, cancel_check)
        if expect_video and not probe.has_video:
            raise InvalidParametersError("Input file does not contain a valid video stream.")
        if not expect_video and not probe.has_audio:
            raise InvalidParametersError("Input file does not contain a valid audio stream.")

        subtype = None
        if not expect_video and input_path.suffix.lower() == ".m4a":
            subtype = "m4a"
        elif not expect_video and input_path.suffix.lower() == ".aac":
            subtype = "aac"

        report = probe.to_safe_metadata(filename=original_name, media_subtype=subtype)
        out_name = build_output_filename(original_name, "json", suffix="_metadata")
        out_path = workdir / out_name
        out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        validate_media_output(out_path, "json", self._settings)
        return out_path, report

    # ------------------------------------------------------------------ #
    # Audio Operations
    # ------------------------------------------------------------------ #

    def convert_audio(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        target_format: str,
        bitrate_kbps: int = 192,
        sample_rate: int | None = None,
        progress_callback: Callable[[int, str], None] = lambda _p, _m: None,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        ffmpeg_exe, ffprobe_exe = self._require_binaries()
        probe = self._probe_safe(input_path, ffprobe_exe, cancel_check)
        if not probe.has_audio:
            raise InvalidParametersError("Input file does not contain a valid audio stream.")

        pa = probe.primary_audio or {}
        src_rate = pa.get("sample_rate")
        src_channels = pa.get("channels")

        out_name = build_output_filename(original_name, target_format)
        out_path = workdir / out_name
        flags: list[str] = ["-vn"]

        if target_format == "mp3":
            flags.extend(["-c:a", "libmp3lame", "-b:a", f"{bitrate_kbps}k"])
            chosen_rate = sample_rate or (src_rate if src_rate in _MP3_VALID_SAMPLE_RATES else None)
            if chosen_rate:
                flags.extend(["-ar", str(chosen_rate)])
        elif target_format == "wav":
            flags.extend(["-c:a", "pcm_s16le"])
            chosen_rate = sample_rate or src_rate
            if chosen_rate:
                flags.extend(["-ar", str(chosen_rate)])
        else:
            raise InvalidParametersError(f"Unsupported audio target format '{target_format}'.")

        if src_channels and src_channels >= 1:
            flags.extend(["-ac", str(min(src_channels, 2) if target_format == "mp3" else src_channels)])

        self._run_ffmpeg(
            ffmpeg_exe=ffmpeg_exe,
            workdir=workdir,
            input_path=input_path,
            output_path=out_path,
            output_flags=flags,
            expected_duration_seconds=probe.duration_seconds,
            progress_callback=progress_callback,
            progress_label=f"Converting audio to {target_format.upper()}",
            cancel_check=cancel_check,
        )
        meta = validate_media_output(out_path, target_format, self._settings, expect_video=False, expect_audio=True)
        meta["original_size_bytes"] = input_path.stat().st_size
        return out_path, meta

    def compress_audio(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        source_format: str,
        quality: str = "medium",
        bitrate_kbps: int | None = None,
        progress_callback: Callable[[int, str], None] = lambda _p, _m: None,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        ffmpeg_exe, ffprobe_exe = self._require_binaries()
        probe = self._probe_safe(input_path, ffprobe_exe, cancel_check)
        if not probe.has_audio:
            raise InvalidParametersError("Input file does not contain a valid audio stream.")

        pa = probe.primary_audio or {}
        src_rate = pa.get("sample_rate")
        src_channels = pa.get("channels")
        src_bps = pa.get("bitrate_bps") or probe.bitrate_bps
        original_size = input_path.stat().st_size

        target_kbps = bitrate_kbps if bitrate_kbps is not None else _AUDIO_QUALITY_KBPS[quality]
        is_m4a = source_format == "aac" and (
            input_path.suffix.lower() == ".m4a"
            or any(tok in probe.container_format.lower() for tok in ("m4a", "mp4", "mov"))
        )
        file_ext = "m4a" if is_m4a else source_format

        out_name = build_output_filename(original_name, file_ext, suffix="_compressed")
        out_path = workdir / out_name

        # Guard against useless lossy upsampling when source is already at or below target bitrate
        if src_bps is not None and (target_kbps * 1000) >= src_bps:
            shutil.copyfile(input_path, out_path)
            val_meta = validate_media_output(
                out_path, source_format, self._settings, expect_video=False, expect_audio=True
            )
            val_meta.update({
                "quality": quality,
                "target_bitrate_kbps": target_kbps,
                "original_size_bytes": original_size,
                "attempted_compressed_size_bytes": original_size,
                "output_size_bytes": original_size,
                "size_reduction_bytes": 0,
                "reduction_percent": 0.0,
                "preserved_original": True,
                "lossy_compression": True,
                "note": (
                    "Target bitrate is greater than or equal to source bitrate; "
                    "original audio bytes were preserved to prevent unnecessary quality loss."
                ),
            })
            return out_path, val_meta

        attempt_path = workdir / f"_audio_compress_attempt.{file_ext}"
        flags: list[str] = ["-vn"]
        if source_format == "mp3":
            flags.extend(["-c:a", "libmp3lame", "-b:a", f"{target_kbps}k"])
            if src_rate and src_rate in _MP3_VALID_SAMPLE_RATES:
                flags.extend(["-ar", str(src_rate)])
            if src_channels:
                flags.extend(["-ac", str(min(src_channels, 2))])
        else:
            # AAC / M4A container
            flags.extend(["-c:a", "aac", "-b:a", f"{target_kbps}k"])
            if is_m4a:
                flags.extend(["-movflags", "+faststart"])
            else:
                flags.extend(["-f", "adts"])
            if src_rate:
                flags.extend(["-ar", str(src_rate)])
            if src_channels:
                flags.extend(["-ac", str(src_channels)])

        self._run_ffmpeg(
            ffmpeg_exe=ffmpeg_exe,
            workdir=workdir,
            input_path=input_path,
            output_path=attempt_path,
            output_flags=flags,
            expected_duration_seconds=probe.duration_seconds,
            progress_callback=progress_callback,
            progress_label=f"Compressing audio ({target_kbps} kbps)",
            cancel_check=cancel_check,
        )

        attempted_size = attempt_path.stat().st_size
        preserved_original = False
        if attempted_size >= original_size:
            shutil.copyfile(input_path, out_path)
            attempt_path.unlink(missing_ok=True)
            preserved_original = True
        else:
            attempt_path.replace(out_path)

        val_meta = validate_media_output(
            out_path,
            source_format,
            self._settings,
            expect_video=False,
            expect_audio=True,
        )
        final_size = out_path.stat().st_size
        reduction_bytes = original_size - final_size
        reduction_pct = round((reduction_bytes / original_size) * 100.0, 2) if original_size > 0 else 0.0
        val_meta.update({
            "quality": quality,
            "target_bitrate_kbps": target_kbps,
            "original_size_bytes": original_size,
            "attempted_compressed_size_bytes": attempted_size,
            "output_size_bytes": final_size,
            "size_reduction_bytes": reduction_bytes,
            "reduction_percent": reduction_pct,
            "preserved_original": preserved_original,
            "lossy_compression": True,
        })
        if preserved_original:
            val_meta["note"] = (
                "Re-encoding produced a larger or equal file size; "
                "original audio bytes were preserved to avoid quality degradation and bloat."
            )
        return out_path, val_meta

    # ------------------------------------------------------------------ #
    # Expanded Video & Audio Operations
    # ------------------------------------------------------------------ #

    def video_to_gif(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        start_time: float = 0.0,
        duration: float | None = None,
        fps: int = 10,
        max_width: int = 480,
        loop_count: int = 0,
        progress_callback: Callable[[int, str], None] = lambda _p, _m: None,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        ffmpeg_exe, ffprobe_exe = self._require_binaries()
        probe = self._probe_safe(input_path, ffprobe_exe, cancel_check)
        if not probe.has_video:
            raise InvalidParametersError("Input file does not contain a valid video stream.")

        total_dur = probe.duration_seconds or 0.0
        if start_time < 0 or start_time >= total_dur:
            raise InvalidParametersError(
                f"GIF start_time ({start_time}s) must be >= 0 and less than video duration ({total_dur:.2f}s)."
            )
        remaining = max(0.0, total_dur - start_time)
        max_gif_dur = float(self._settings.max_gif_duration_seconds)
        if duration is None:
            eff_dur = min(5.0, remaining, max_gif_dur)
        else:
            if duration <= 0:
                raise InvalidParametersError("Parameter 'duration' must be greater than 0.")
            if duration > max_gif_dur:
                raise InvalidParametersError(
                    f"GIF duration cannot exceed {self._settings.max_gif_duration_seconds} seconds."
                )
            if start_time + duration > total_dur + 0.05:
                raise InvalidParametersError(
                    f"GIF clip window ({start_time}s + {duration}s) exceeds video duration ({total_dur:.2f}s)."
                )
            eff_dur = min(duration, remaining)

        if eff_dur < 0.1:
            raise InvalidParametersError("GIF clip duration must be at least 0.1 seconds.")

        out_name = build_output_filename(original_name, "gif", suffix="_clip")
        out_path = workdir / out_name
        filter_graph = (
            f"fps={fps},scale='min({max_width},iw)':-1:flags=lanczos,"
            f"split[s0][s1];[s0]palettegen=stats_mode=diff[p];[s1][p]paletteuse=dither=bayer"
        )
        output_flags = [
            "-ss", f"{start_time:.3f}",
            "-t", f"{eff_dur:.3f}",
            "-vf", filter_graph,
            "-loop", str(loop_count),
            "-an",
        ]
        self._run_ffmpeg(
            ffmpeg_exe=ffmpeg_exe,
            workdir=workdir,
            input_path=input_path,
            output_path=out_path,
            output_flags=output_flags,
            expected_duration_seconds=eff_dur,
            progress_callback=progress_callback,
            progress_label="Converting video clip to animated GIF",
            cancel_check=cancel_check,
        )
        val_meta = validate_media_output(out_path, "gif", self._settings)
        val_meta.update({
            "start_time_seconds": round(start_time, 3),
            "clip_duration_seconds": round(eff_dur, 3),
            "fps": fps,
            "max_width": max_width,
            "loop_count": loop_count,
        })
        return out_path, val_meta

    def mute_video(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        source_format: str,
        progress_callback: Callable[[int, str], None] = lambda _p, _m: None,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        ffmpeg_exe, ffprobe_exe = self._require_binaries()
        probe = self._probe_safe(input_path, ffprobe_exe, cancel_check)
        if not probe.has_video:
            raise InvalidParametersError("Input file does not contain a valid video stream.")

        out_name = build_output_filename(original_name, source_format, suffix="_muted")
        out_path = workdir / out_name
        output_flags = ["-c:v", "copy", "-an"]
        if source_format in {"mp4", "mov"}:
            output_flags.extend(["-movflags", "+faststart"])

        self._run_ffmpeg(
            ffmpeg_exe=ffmpeg_exe,
            workdir=workdir,
            input_path=input_path,
            output_path=out_path,
            output_flags=output_flags,
            expected_duration_seconds=probe.duration_seconds,
            progress_callback=progress_callback,
            progress_label="Removing audio track from video",
            cancel_check=cancel_check,
        )
        val_meta = validate_media_output(
            out_path,
            source_format,
            self._settings,
            expect_video=True,
            expect_audio=False,
        )
        if val_meta.get("has_audio"):
            raise ProcessingError("Muted output unexpectedly retains an audio stream.")
        val_meta["had_audio_originally"] = probe.has_audio
        return out_path, val_meta

    def resize_video(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        source_format: str,
        width: int | None = None,
        height: int | None = None,
        maintain_aspect_ratio: bool = True,
        crf: int | None = None,
        progress_callback: Callable[[int, str], None] = lambda _p, _m: None,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        ffmpeg_exe, ffprobe_exe = self._require_binaries()
        probe = self._probe_safe(input_path, ffprobe_exe, cancel_check)
        if not probe.has_video:
            raise InvalidParametersError("Input file does not contain a valid video stream.")

        pv = probe.primary_video or {}
        orig_w = pv.get("width") or 0
        orig_h = pv.get("height") or 0
        if orig_w < 2 or orig_h < 2:
            raise InvalidParametersError("Source video has invalid pixel dimensions.")
        if width is None and height is None:
            raise InvalidParametersError("Provide at least 'width' or 'height' to resize video.")

        if maintain_aspect_ratio:
            if width is not None and height is not None:
                scale = min(width / orig_w, height / orig_h)
                raw_w = int(round(orig_w * scale))
                raw_h = int(round(orig_h * scale))
            elif width is not None:
                raw_w = width
                raw_h = int(round(orig_h * (width / orig_w)))
            else:
                assert height is not None
                raw_h = height
                raw_w = int(round(orig_w * (height / orig_h)))
        else:
            if width is None or height is None:
                raise InvalidParametersError(
                    "Both 'width' and 'height' are required when maintain_aspect_ratio is false."
                )
            raw_w = width
            raw_h = height

        new_w = max(2, (raw_w // 2) * 2)
        new_h = max(2, (raw_h // 2) * 2)
        if new_w > self._settings.max_media_dimension or new_h > self._settings.max_media_dimension:
            raise InvalidParametersError(
                f"Target dimensions ({new_w}x{new_h}) exceed maximum allowed ({self._settings.max_media_dimension})."
            )

        out_name = build_output_filename(original_name, source_format, suffix=f"_{new_w}x{new_h}")
        out_path = workdir / out_name
        eff_crf_h264 = crf if crf is not None else 23
        eff_crf_vp9 = crf if crf is not None else 32
        flags = _video_codec_args(
            container_format=source_format,
            crf_h264=eff_crf_h264,
            crf_vp9=eff_crf_vp9,
            audio_kbps=160,
            has_audio=probe.has_audio,
            preserve_audio=True,
            vf_filters=[f"scale={new_w}:{new_h}:flags=lanczos"],
            source_width=new_w,
            source_height=new_h,
        )
        self._run_ffmpeg(
            ffmpeg_exe=ffmpeg_exe,
            workdir=workdir,
            input_path=input_path,
            output_path=out_path,
            output_flags=flags,
            expected_duration_seconds=probe.duration_seconds,
            progress_callback=progress_callback,
            progress_label=f"Resizing video to {new_w}x{new_h}",
            cancel_check=cancel_check,
        )
        val_meta = validate_media_output(
            out_path,
            source_format,
            self._settings,
            expect_video=True,
            expect_audio=probe.has_audio,
        )
        val_meta.update({
            "original_width": orig_w,
            "original_height": orig_h,
            "target_width": new_w,
            "target_height": new_h,
            "maintain_aspect_ratio": maintain_aspect_ratio,
        })
        return out_path, val_meta

    def watermark_video(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        source_format: str,
        text: str,
        position: str = "bottom_right",
        opacity: float = 0.45,
        font_size: int = 32,
        color: str = "#FFFFFF",
        progress_callback: Callable[[int, str], None] = lambda _p, _m: None,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        clean_text = (text or "").strip()
        if not clean_text or len(clean_text) > 120:
            raise InvalidParametersError("Watermark 'text' must be between 1 and 120 characters.")
        pos = position.lower().strip()
        if pos not in {"bottom_right", "bottom_left", "top_right", "top_left", "center", "tile"}:
            raise InvalidParametersError("Invalid watermark 'position'.")
        if opacity < 0.05 or opacity > 1.0:
            raise InvalidParametersError("Parameter 'opacity' must be between 0.05 and 1.0.")
        if font_size < 10 or font_size > 200:
            raise InvalidParametersError("Parameter 'font_size' must be between 10 and 200.")
        rgb_color = parse_rgb_background(color)

        ffmpeg_exe, ffprobe_exe = self._require_binaries()
        probe = self._probe_safe(input_path, ffprobe_exe, cancel_check)
        if not probe.has_video:
            raise InvalidParametersError("Input file does not contain a valid video stream.")
        pv = probe.primary_video or {}
        orig_w = pv.get("width") or 0
        orig_h = pv.get("height") or 0
        if orig_w < 2 or orig_h < 2:
            raise InvalidParametersError("Source video has invalid pixel dimensions.")
        even_w = (orig_w // 2) * 2
        even_h = (orig_h // 2) * 2

        overlay_path = workdir / "_watermark_overlay.png"
        layer = render_text_watermark_layer(
            width=even_w,
            height=even_h,
            text=clean_text,
            position=pos,
            opacity=opacity,
            font_size=font_size,
            rgb_color=rgb_color,
        )
        try:
            layer.save(str(overlay_path), format="PNG")
        finally:
            layer.close()

        out_name = build_output_filename(original_name, source_format, suffix="_watermarked")
        out_path = workdir / out_name
        codec_flags = _video_codec_args(
            container_format=source_format,
            crf_h264=22,
            crf_vp9=30,
            audio_kbps=160,
            has_audio=probe.has_audio,
            preserve_audio=True,
        )
        # Filter-safe compositing via pre-rendered RGBA PNG avoids drawtext escaping & fontconfig bugs
        base_filter = (
            f"[0:v]scale={even_w}:{even_h},format=rgba[base];"
            f"[base][1:v]overlay=0:0:format=auto,format=yuv420p[vout]"
        )
        output_flags: list[str] = [
            "-filter_complex", base_filter,
            "-map", "[vout]",
            *(["-map", "0:a?"] if probe.has_audio else []),
            *codec_flags,
        ]
        try:
            self._run_ffmpeg(
                ffmpeg_exe=ffmpeg_exe,
                workdir=workdir,
                input_path=input_path,
                extra_inputs=[([], overlay_path)],
                output_path=out_path,
                output_flags=output_flags,
                expected_duration_seconds=probe.duration_seconds,
                progress_callback=progress_callback,
                progress_label="Applying watermark overlay to video",
                cancel_check=cancel_check,
            )
        finally:
            overlay_path.unlink(missing_ok=True)

        val_meta = validate_media_output(
            out_path,
            source_format,
            self._settings,
            expect_video=True,
            expect_audio=probe.has_audio,
        )
        val_meta.update({
            "watermark_position": pos,
            "opacity": opacity,
            "font_size": font_size,
        })
        return out_path, val_meta

    def merge_videos(
        self,
        *,
        input_paths: list[Path],
        workdir: Path,
        original_name: str,
        target_width: int | None = None,
        target_height: int | None = None,
        crf: int = 23,
        progress_callback: Callable[[int, str], None] = lambda _p, _m: None,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        if len(input_paths) < 2:
            raise InvalidParametersError("Merging videos requires at least 2 video files.")
        if len(input_paths) > self._settings.max_media_merge_files:
            raise InvalidParametersError(
                f"Video merge supports at most {self._settings.max_media_merge_files} files per job."
            )

        ffmpeg_exe, ffprobe_exe = self._require_binaries()
        probes: list[MediaProbeResult] = []
        total_dur = 0.0
        for p in input_paths:
            pr = self._probe_safe(p, ffprobe_exe, cancel_check)
            if not pr.has_video:
                raise InvalidParametersError(f"Video file '{p.name}' does not contain a valid video stream.")
            probes.append(pr)
            total_dur += pr.duration_seconds or 0.0

        if total_dur > self._settings.max_media_duration_seconds:
            raise InvalidParametersError(
                f"Combined video duration ({total_dur:.1f}s) exceeds maximum allowed "
                f"({self._settings.max_media_duration_seconds}s)."
            )

        pv0 = probes[0].primary_video or {}
        base_w = min(pv0.get("width") or 640, self._settings.max_media_dimension)
        base_h = min(pv0.get("height") or 360, self._settings.max_media_dimension)
        if target_width is not None and target_height is not None:
            out_w, out_h = target_width, target_height
        elif target_width is not None:
            out_w = target_width
            out_h = max(2, int(round(base_h * (out_w / max(base_w, 1)))))
        elif target_height is not None:
            out_h = target_height
            out_w = max(2, int(round(base_w * (out_h / max(base_h, 1)))))
        else:
            out_w, out_h = base_w, base_h

        out_w = max(2, min((out_w // 2) * 2, self._settings.max_media_dimension))
        out_h = max(2, min((out_h // 2) * 2, self._settings.max_media_dimension))
        any_audio = any(pr.has_audio for pr in probes)

        filter_parts: list[str] = []
        concat_inputs: list[str] = []
        for idx, pr in enumerate(probes):
            filter_parts.append(
                f"[{idx}:v]scale={out_w}:{out_h}:force_original_aspect_ratio=decrease,"
                f"pad={out_w}:{out_h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,"
                f"format=yuv420p,setpts=PTS-STARTPTS[v{idx}]"
            )
            concat_inputs.append(f"[v{idx}]")
            if any_audio:
                if pr.has_audio:
                    filter_parts.append(
                        f"[{idx}:a]aresample=44100,aformat=channel_layouts=stereo,asetpts=PTS-STARTPTS[a{idx}]"
                    )
                else:
                    clip_d = max(0.05, pr.duration_seconds or 0.1)
                    filter_parts.append(
                        f"anullsrc=channel_layout=stereo:sample_rate=44100,atrim=0:{clip_d:.4f},"
                        f"asetpts=PTS-STARTPTS[a{idx}]"
                    )
                concat_inputs.append(f"[a{idx}]")

        a_count = 1 if any_audio else 0
        out_map = "[vout][aout]" if any_audio else "[vout]"
        filter_parts.append(f"{''.join(concat_inputs)}concat=n={len(probes)}:v=1:a={a_count}{out_map}")

        out_name = build_output_filename(original_name, "mp4", suffix="_merged")
        out_path = workdir / out_name
        codec_flags = _video_codec_args(
            container_format="mp4",
            crf_h264=crf,
            audio_kbps=160,
            has_audio=any_audio,
            preserve_audio=any_audio,
        )
        output_flags = [
            "-filter_complex", ";".join(filter_parts),
            "-map", "[vout]",
            *(["-map", "[aout]"] if any_audio else []),
            *codec_flags,
        ]
        self._run_ffmpeg(
            ffmpeg_exe=ffmpeg_exe,
            workdir=workdir,
            input_path=input_paths[0],
            extra_inputs=[([], p) for p in input_paths[1:]],
            output_path=out_path,
            output_flags=output_flags,
            expected_duration_seconds=total_dur,
            progress_callback=progress_callback,
            progress_label=f"Merging {len(input_paths)} video clips",
            cancel_check=cancel_check,
        )
        val_meta = validate_media_output(
            out_path,
            "mp4",
            self._settings,
            expect_video=True,
            expect_audio=any_audio,
        )
        val_meta.update({
            "merged_clip_count": len(input_paths),
            "target_width": out_w,
            "target_height": out_h,
        })
        return out_path, val_meta

    def extract_video_frames(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        interval_seconds: float = 1.0,
        output_format: str = "jpg",
        quality: int = 90,
        max_frames: int = 10,
        progress_callback: Callable[[int, str], None] = lambda _p, _m: None,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        import zipfile

        ffmpeg_exe, ffprobe_exe = self._require_binaries()
        probe = self._probe_safe(input_path, ffprobe_exe, cancel_check)
        if not probe.has_video:
            raise InvalidParametersError("Input file does not contain a valid video stream.")

        target_fmt = output_format.lower().strip()
        if target_fmt not in {"jpg", "png"}:
            raise InvalidParametersError("Parameter 'output_format' must be 'jpg' or 'png'.")
        if max_frames < 1 or max_frames > self._settings.max_video_extract_frames:
            raise InvalidParametersError(
                f"Parameter 'max_frames' must be between 1 and {self._settings.max_video_extract_frames}."
            )

        frames_dir = workdir / "_extracted_frames"
        frames_dir.mkdir(parents=True, exist_ok=True)
        out_pattern = frames_dir / f"frame_%03d.{target_fmt}"

        output_flags = ["-vf", f"fps={1.0 / interval_seconds:.6f}", "-frames:v", str(max_frames)]
        if target_fmt == "jpg":
            qscale = max(1, min(31, round(31 - ((quality - 1) / 99.0) * 30)))
            output_flags.extend(["-c:v", "mjpeg", "-q:v", str(qscale), "-f", "image2"])
        else:
            output_flags.extend(["-c:v", "png", "-f", "image2"])

        out_name = build_output_filename(original_name, "zip", suffix="_frames")
        out_path = workdir / out_name
        try:
            self._run_ffmpeg(
                ffmpeg_exe=ffmpeg_exe,
                workdir=workdir,
                input_path=input_path,
                output_path=out_pattern,
                output_flags=output_flags,
                expected_duration_seconds=probe.duration_seconds,
                progress_callback=progress_callback,
                progress_label="Extracting video frames",
                cancel_check=cancel_check,
            )
            extracted = sorted(frames_dir.glob(f"frame_*.{target_fmt}"))
            if not extracted:
                raise ProcessingError("No frames could be extracted with the requested interval.")

            with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for frame_file in extracted:
                    zf.write(frame_file, arcname=frame_file.name)
        finally:
            shutil.rmtree(frames_dir, ignore_errors=True)

        val_meta = validate_media_output(out_path, "zip", self._settings)
        val_meta.update({
            "frame_count": len(extracted),
            "frame_format": target_fmt,
            "interval_seconds": interval_seconds,
            "video_duration_seconds": probe.duration_seconds,
        })
        return out_path, val_meta

    def trim_audio(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        source_format: str,
        start_time: float = 0.0,
        end_time: float | None = None,
        duration: float | None = None,
        progress_callback: Callable[[int, str], None] = lambda _p, _m: None,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        ffmpeg_exe, ffprobe_exe = self._require_binaries()
        probe = self._probe_safe(input_path, ffprobe_exe, cancel_check)
        if not probe.has_audio:
            raise InvalidParametersError("Input file does not contain a valid audio stream.")

        total_dur = probe.duration_seconds or 0.0
        eff_duration, eff_end = _resolve_trim_window(start_time, end_time, duration, total_dur)
        pa = probe.primary_audio or {}
        is_m4a = _detect_is_m4a(input_path, source_format, probe)
        file_ext = "m4a" if is_m4a else source_format
        src_bps = pa.get("bitrate_bps") or probe.bitrate_bps
        target_kbps = max(96, min(320, round(src_bps / 1000))) if src_bps else 192

        out_name = build_output_filename(original_name, file_ext, suffix="_trimmed")
        out_path = workdir / out_name
        enc_flags = _audio_encode_flags(
            target_format=source_format,
            is_m4a=is_m4a,
            src_rate=pa.get("sample_rate"),
            src_channels=pa.get("channels"),
            bitrate_kbps=target_kbps,
        )
        output_flags = ["-vn", "-ss", f"{start_time:.3f}", "-t", f"{eff_duration:.3f}", *enc_flags]
        self._run_ffmpeg(
            ffmpeg_exe=ffmpeg_exe,
            workdir=workdir,
            input_path=input_path,
            output_path=out_path,
            output_flags=output_flags,
            expected_duration_seconds=eff_duration,
            progress_callback=progress_callback,
            progress_label="Trimming audio clip",
            cancel_check=cancel_check,
        )
        val_meta = validate_media_output(
            out_path, source_format, self._settings, expect_video=False, expect_audio=True
        )
        val_meta.update({
            "trim_start_seconds": round(start_time, 3),
            "trim_end_seconds": round(eff_end, 3),
            "requested_duration_seconds": round(eff_duration, 3),
            "original_duration_seconds": total_dur,
        })
        return out_path, val_meta

    def merge_audio(
        self,
        *,
        input_paths: list[Path],
        workdir: Path,
        original_name: str,
        output_format: str = "mp3",
        bitrate_kbps: int = 192,
        progress_callback: Callable[[int, str], None] = lambda _p, _m: None,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        if len(input_paths) < 2:
            raise InvalidParametersError("Merging audio requires at least 2 audio files.")
        if len(input_paths) > self._settings.max_media_merge_files:
            raise InvalidParametersError(
                f"Audio merge supports at most {self._settings.max_media_merge_files} files per job."
            )
        target_fmt = output_format.lower().strip()
        if target_fmt not in {"mp3", "wav"}:
            raise InvalidParametersError("Parameter 'output_format' must be 'mp3' or 'wav'.")

        ffmpeg_exe, ffprobe_exe = self._require_binaries()
        probes: list[MediaProbeResult] = []
        total_dur = 0.0
        for p in input_paths:
            pr = self._probe_safe(p, ffprobe_exe, cancel_check)
            if not pr.has_audio:
                raise InvalidParametersError(f"Audio file '{p.name}' does not contain a valid audio stream.")
            probes.append(pr)
            total_dur += pr.duration_seconds or 0.0

        if total_dur > self._settings.max_media_duration_seconds:
            raise InvalidParametersError(
                f"Combined audio duration ({total_dur:.1f}s) exceeds maximum allowed "
                f"({self._settings.max_media_duration_seconds}s)."
            )

        filter_parts: list[str] = []
        concat_labels: list[str] = []
        for idx in range(len(probes)):
            filter_parts.append(
                f"[{idx}:a]aresample=44100,aformat=channel_layouts=stereo,asetpts=PTS-STARTPTS[a{idx}]"
            )
            concat_labels.append(f"[a{idx}]")
        filter_parts.append(f"{''.join(concat_labels)}concat=n={len(probes)}:v=0:a=1[aout]")

        out_name = build_output_filename(original_name, target_fmt, suffix="_merged")
        out_path = workdir / out_name
        enc_flags = _audio_encode_flags(
            target_format=target_fmt,
            is_m4a=False,
            src_rate=44100,
            src_channels=2,
            bitrate_kbps=bitrate_kbps,
        )
        output_flags = [
            "-filter_complex", ";".join(filter_parts),
            "-map", "[aout]",
            *enc_flags,
        ]
        self._run_ffmpeg(
            ffmpeg_exe=ffmpeg_exe,
            workdir=workdir,
            input_path=input_paths[0],
            extra_inputs=[([], p) for p in input_paths[1:]],
            output_path=out_path,
            output_flags=output_flags,
            expected_duration_seconds=total_dur,
            progress_callback=progress_callback,
            progress_label=f"Merging {len(input_paths)} audio tracks",
            cancel_check=cancel_check,
        )
        val_meta = validate_media_output(
            out_path, target_fmt, self._settings, expect_video=False, expect_audio=True
        )
        val_meta["merged_track_count"] = len(input_paths)
        return out_path, val_meta

    def adjust_audio_volume(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        source_format: str,
        volume_percent: float | None = None,
        gain_db: float | None = None,
        progress_callback: Callable[[int, str], None] = lambda _p, _m: None,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        if volume_percent is not None and gain_db is not None:
            raise InvalidParametersError("Provide either 'volume_percent' or 'gain_db', not both.")
        if volume_percent is None and gain_db is None:
            raise InvalidParametersError("Provide either 'volume_percent' or 'gain_db'.")

        ffmpeg_exe, ffprobe_exe = self._require_binaries()
        probe = self._probe_safe(input_path, ffprobe_exe, cancel_check)
        if not probe.has_audio:
            raise InvalidParametersError("Input file does not contain a valid audio stream.")

        pa = probe.primary_audio or {}
        is_m4a = _detect_is_m4a(input_path, source_format, probe)
        file_ext = "m4a" if is_m4a else source_format
        src_bps = pa.get("bitrate_bps") or probe.bitrate_bps
        target_kbps = max(96, min(320, round(src_bps / 1000))) if src_bps else 192

        vol_expr = f"{gain_db:.2f}dB" if gain_db is not None else f"{volume_percent / 100.0:.4f}"
        out_name = build_output_filename(original_name, file_ext, suffix="_volume")
        out_path = workdir / out_name
        enc_flags = _audio_encode_flags(
            target_format=source_format,
            is_m4a=is_m4a,
            src_rate=pa.get("sample_rate"),
            src_channels=pa.get("channels"),
            bitrate_kbps=target_kbps,
        )
        output_flags = ["-vn", "-af", f"volume={vol_expr}", *enc_flags]
        self._run_ffmpeg(
            ffmpeg_exe=ffmpeg_exe,
            workdir=workdir,
            input_path=input_path,
            output_path=out_path,
            output_flags=output_flags,
            expected_duration_seconds=probe.duration_seconds,
            progress_callback=progress_callback,
            progress_label="Adjusting audio volume",
            cancel_check=cancel_check,
        )
        val_meta = validate_media_output(
            out_path, source_format, self._settings, expect_video=False, expect_audio=True
        )
        val_meta["volume_filter"] = vol_expr
        return out_path, val_meta

    def adjust_audio_speed(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        source_format: str,
        speed: float = 1.25,
        progress_callback: Callable[[int, str], None] = lambda _p, _m: None,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        if speed < 0.5 or speed > 2.0:
            raise InvalidParametersError("Parameter 'speed' must be between 0.5 and 2.0.")

        ffmpeg_exe, ffprobe_exe = self._require_binaries()
        probe = self._probe_safe(input_path, ffprobe_exe, cancel_check)
        if not probe.has_audio:
            raise InvalidParametersError("Input file does not contain a valid audio stream.")

        pa = probe.primary_audio or {}
        is_m4a = _detect_is_m4a(input_path, source_format, probe)
        file_ext = "m4a" if is_m4a else source_format
        src_bps = pa.get("bitrate_bps") or probe.bitrate_bps
        target_kbps = max(96, min(320, round(src_bps / 1000))) if src_bps else 192

        out_name = build_output_filename(original_name, file_ext, suffix=f"_speed_{speed:.2f}")
        out_path = workdir / out_name
        enc_flags = _audio_encode_flags(
            target_format=source_format,
            is_m4a=is_m4a,
            src_rate=pa.get("sample_rate"),
            src_channels=pa.get("channels"),
            bitrate_kbps=target_kbps,
        )
        output_flags = ["-vn", "-af", f"atempo={speed:.4f}", *enc_flags]
        expected_dur = (probe.duration_seconds / speed) if probe.duration_seconds else None
        self._run_ffmpeg(
            ffmpeg_exe=ffmpeg_exe,
            workdir=workdir,
            input_path=input_path,
            output_path=out_path,
            output_flags=output_flags,
            expected_duration_seconds=expected_dur,
            progress_callback=progress_callback,
            progress_label=f"Adjusting audio playback speed ({speed:.2f}x)",
            cancel_check=cancel_check,
        )
        val_meta = validate_media_output(
            out_path, source_format, self._settings, expect_video=False, expect_audio=True
        )
        val_meta.update({
            "speed_factor": speed,
            "original_duration_seconds": probe.duration_seconds,
        })
        return out_path, val_meta
