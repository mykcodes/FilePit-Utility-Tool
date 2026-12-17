"""Safe FFprobe media inspection and timestamp parsing utilities."""

from __future__ import annotations

import json
import logging
import math
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from app.config import Settings
from app.core.exceptions import InvalidParametersError, MissingDependencyError, ProcessingError, ProcessingTimeoutError
from app.engines.media.discovery import discover_ffprobe, popen_subprocess_kwargs, terminate_process_tree

logger = logging.getLogger(__name__)

_MAX_STDERR_BYTES = 64 * 1024
_MAX_STDOUT_BYTES = 512 * 1024


def _safe_int(val: Any) -> int | None:
    if val in (None, "", "N/A"):
        return None
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return None


def _safe_float(val: Any) -> float | None:
    if val in (None, "", "N/A"):
        return None
    try:
        parsed = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed):
        return None
    return parsed


def _parse_fps(rate_str: Any) -> float | None:
    if not rate_str or not isinstance(rate_str, str) or rate_str in {"0/0", "N/A"}:
        return None
    if "/" in rate_str:
        num_s, den_s = rate_str.split("/", 1)
        num = _safe_float(num_s)
        den = _safe_float(den_s)
        if num is not None and den and den > 0:
            val = num / den
            return round(val, 3) if val > 0 else None
        return None
    val = _safe_float(rate_str)
    return round(val, 3) if val and val > 0 else None


def parse_media_timestamp(value: Any, *, field_name: str = "timestamp") -> float:
    """Parse float seconds or HH:MM:SS(.ms) / MM:SS(.ms) into validated non-negative seconds."""
    if value is None or isinstance(value, bool):
        raise InvalidParametersError(f"Parameter '{field_name}' must be a non-negative number or timestamp string.")

    if isinstance(value, (int, float)):
        parsed = float(value)
        if not math.isfinite(parsed) or parsed < 0:
            raise InvalidParametersError(f"Parameter '{field_name}' must be a finite value >= 0.")
        return round(parsed, 3)

    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            raise InvalidParametersError(f"Parameter '{field_name}' cannot be empty.")
        if ":" not in raw:
            parsed_num = _safe_float(raw)
            if parsed_num is None or parsed_num < 0:
                raise InvalidParametersError(
                    f"Parameter '{field_name}' must be non-negative seconds or HH:MM:SS format."
                )
            return round(parsed_num, 3)

        parts = raw.split(":")
        if len(parts) not in (2, 3):
            raise InvalidParametersError(
                f"Parameter '{field_name}' must use seconds, MM:SS, or HH:MM:SS format."
            )
        try:
            nums = [float(p) for p in parts]
        except ValueError as exc:
            raise InvalidParametersError(f"Invalid timestamp '{raw}' in parameter '{field_name}'.") from exc
        if any(not math.isfinite(n) or n < 0 for n in nums):
            raise InvalidParametersError(f"Timestamp '{raw}' in '{field_name}' cannot contain negative parts.")
        if len(nums) == 2:
            mins, secs = nums
            if secs >= 60:
                raise InvalidParametersError(f"Seconds component in '{raw}' must be < 60.")
            total = mins * 60.0 + secs
        else:
            hrs, mins, secs = nums
            if mins >= 60 or secs >= 60:
                raise InvalidParametersError(f"Minutes and seconds in '{raw}' must be < 60.")
            total = hrs * 3600.0 + mins * 60.0 + secs
        return round(total, 3)

    raise InvalidParametersError(f"Parameter '{field_name}' has unsupported type.")


@dataclass(slots=True)
class MediaProbeResult:
    """Safe, path-free metadata summary extracted by FFprobe."""

    container_format: str
    duration_seconds: float | None
    bitrate_bps: int | None
    file_size_bytes: int
    stream_count: int
    video_streams: list[dict[str, Any]] = field(default_factory=list)
    audio_streams: list[dict[str, Any]] = field(default_factory=list)
    other_streams: list[dict[str, Any]] = field(default_factory=list)

    @property
    def has_video(self) -> bool:
        return len(self.video_streams) > 0

    @property
    def has_audio(self) -> bool:
        return len(self.audio_streams) > 0

    @property
    def primary_video(self) -> dict[str, Any] | None:
        return self.video_streams[0] if self.video_streams else None

    @property
    def primary_audio(self) -> dict[str, Any] | None:
        return self.audio_streams[0] if self.audio_streams else None

    @property
    def has_unknown_codec(self) -> bool:
        for stream in (*self.video_streams, *self.audio_streams):
            cname = (stream.get("codec_name") or "").lower()
            if not cname or cname in {"unknown", "none"}:
                return True
        return False

    def to_safe_metadata(self, *, filename: str | None = None, media_subtype: str | None = None) -> dict[str, Any]:
        pv = self.primary_video
        pa = self.primary_audio
        payload: dict[str, Any] = {
            "container_format": self.container_format,
            "duration_seconds": self.duration_seconds,
            "bitrate_bps": self.bitrate_bps,
            "file_size_bytes": self.file_size_bytes,
            "stream_count": self.stream_count,
            "has_video": self.has_video,
            "has_audio": self.has_audio,
        }
        if filename is not None:
            payload["filename"] = filename
        if media_subtype is not None:
            payload["media_subtype"] = media_subtype
        if pv is not None:
            payload.update({
                "width": pv["width"],
                "height": pv["height"],
                "frame_rate": pv["frame_rate"],
                "video_codec": pv["codec_name"],
                "pixel_format": pv["pixel_format"],
                "video_bitrate_bps": pv["bitrate_bps"],
            })
        if pa is not None:
            channels = pa["channels"]
            layout = pa["channel_layout"]
            if not layout and channels is not None:
                layout = "mono" if channels == 1 else ("stereo" if channels == 2 else f"{channels} channels")
            payload.update({
                "audio_codec": pa["codec_name"],
                "audio_bitrate_bps": pa["bitrate_bps"],
                "sample_rate": pa["sample_rate"],
                "channels": channels,
                "channel_layout": layout,
            })
            if not self.has_video:
                payload["codec"] = pa["codec_name"]
        if self.has_video:
            payload["audio_streams"] = [
                {
                    "index": s["index"],
                    "codec": s["codec_name"],
                    "sample_rate": s["sample_rate"],
                    "channels": s["channels"],
                    "channel_layout": s["channel_layout"],
                    "bitrate_bps": s["bitrate_bps"],
                }
                for s in self.audio_streams
            ]
        return payload


def _drain_stream_capped(stream: Any, chunks: list[bytes], limit_bytes: int) -> None:
    total = 0
    try:
        while True:
            chunk = stream.read(4096)
            if not chunk:
                break
            if total < limit_bytes:
                keep = chunk[: limit_bytes - total]
                chunks.append(keep)
                total += len(keep)
    except Exception:
        pass


def probe_media_file(
    file_path: Path,
    settings: Settings,
    *,
    ffprobe_exe: Path | None = None,
    timeout_seconds: int | None = None,
    cancel_check: Callable[[], bool] = lambda: False,
) -> MediaProbeResult:
    """Inspect a local media file with ffprobe using shell=False and file-only protocol restriction."""
    resolved_probe = ffprobe_exe if ffprobe_exe is not None else discover_ffprobe(settings)
    if resolved_probe is None:
        raise MissingDependencyError(
            "FFprobe is required to inspect media containers and validate outputs.",
            details={"missing_dependency": "ffmpeg"},
        )

    if not file_path.is_file():
        raise ProcessingError("Target media file does not exist for inspection.")

    timeout = min(30, timeout_seconds or settings.processing_timeout_seconds)
    cmd = [
        str(resolved_probe),
        "-v",
        "error",
        "-protocol_whitelist",
        "file",
        "-show_format",
        "-show_streams",
        "-of",
        "json",
        str(file_path),
    ]

    try:
        proc = subprocess.Popen(
            cmd,
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **popen_subprocess_kwargs(),
        )
    except OSError as exc:
        logger.error("Failed to launch ffprobe: %s", exc)
        raise ProcessingError("Unable to execute FFprobe media inspector.") from exc

    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []
    t_out = threading.Thread(target=_drain_stream_capped, args=(proc.stdout, out_chunks, _MAX_STDOUT_BYTES), daemon=True)
    t_err = threading.Thread(target=_drain_stream_capped, args=(proc.stderr, err_chunks, _MAX_STDERR_BYTES), daemon=True)
    t_out.start()
    t_err.start()

    deadline = time.monotonic() + timeout
    try:
        while proc.poll() is None:
            if cancel_check():
                terminate_process_tree(proc)
                raise ProcessingError("Media inspection cancelled by user request.")
            if time.monotonic() >= deadline:
                terminate_process_tree(proc)
                raise ProcessingTimeoutError("FFprobe inspection timed out.")
            time.sleep(0.05)
    finally:
        if proc.poll() is None:
            terminate_process_tree(proc)
        t_out.join(timeout=1.5)
        t_err.join(timeout=1.5)

    stdout_text = b"".join(out_chunks).decode("utf-8", errors="replace")
    stderr_text = b"".join(err_chunks).decode("utf-8", errors="replace").strip()

    if proc.returncode != 0:
        logger.warning("ffprobe failed rc=%s detail=%s", proc.returncode, stderr_text[:200])
        raise ProcessingError("Media container is corrupted, malformed, or unreadable.")

    try:
        raw = json.loads(stdout_text or "{}")
    except json.JSONDecodeError as exc:
        raise ProcessingError("FFprobe returned malformed metadata output.") from exc

    fmt_info = raw.get("format") or {}
    streams_raw = raw.get("streams") or []
    if not isinstance(streams_raw, list) or len(streams_raw) == 0:
        raise ProcessingError("Media container contains zero readable streams.")

    video_streams: list[dict[str, Any]] = []
    audio_streams: list[dict[str, Any]] = []
    other_streams: list[dict[str, Any]] = []
    stream_durations: list[float] = []

    for s in streams_raw:
        if not isinstance(s, dict):
            continue
        stype = (s.get("codec_type") or "").lower()
        disposition = s.get("disposition") or {}
        is_attached_pic = bool(disposition.get("attached_pic"))
        sdur = _safe_float(s.get("duration"))
        if sdur is not None and sdur > 0:
            stream_durations.append(sdur)

        if stype == "video" and not is_attached_pic:
            fps = _parse_fps(s.get("avg_frame_rate")) or _parse_fps(s.get("r_frame_rate"))
            video_streams.append({
                "index": _safe_int(s.get("index")) or 0,
                "codec_name": (s.get("codec_name") or "").lower(),
                "codec_long_name": s.get("codec_long_name") or "",
                "width": _safe_int(s.get("width")),
                "height": _safe_int(s.get("height")),
                "pixel_format": s.get("pix_fmt"),
                "frame_rate": fps,
                "bitrate_bps": _safe_int(s.get("bit_rate")),
                "duration_seconds": sdur,
            })
        elif stype == "audio":
            audio_streams.append({
                "index": _safe_int(s.get("index")) or 0,
                "codec_name": (s.get("codec_name") or "").lower(),
                "codec_long_name": s.get("codec_long_name") or "",
                "sample_rate": _safe_int(s.get("sample_rate")),
                "channels": _safe_int(s.get("channels")),
                "channel_layout": s.get("channel_layout"),
                "bitrate_bps": _safe_int(s.get("bit_rate")),
                "duration_seconds": sdur,
            })
        else:
            other_streams.append({
                "index": _safe_int(s.get("index")) or 0,
                "codec_type": stype or "unknown",
                "codec_name": (s.get("codec_name") or "").lower(),
                "is_attached_pic": is_attached_pic,
            })

    dur = _safe_float(fmt_info.get("duration"))
    if dur is None and stream_durations:
        dur = max(stream_durations)

    return MediaProbeResult(
        container_format=str(fmt_info.get("format_name") or ""),
        duration_seconds=round(dur, 3) if dur is not None else None,
        bitrate_bps=_safe_int(fmt_info.get("bit_rate")),
        file_size_bytes=file_path.stat().st_size,
        stream_count=len(streams_raw),
        video_streams=video_streams,
        audio_streams=audio_streams,
        other_streams=other_streams,
    )
