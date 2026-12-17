"""Media Processing Engine coordinating FFmpeg/FFprobe audio and video operations."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.config import Settings
from app.core.constants import (
    FileCategory,
    MIME_AAC,
    MIME_GIF,
    MIME_JPEG,
    MIME_JSON,
    MIME_MKV,
    MIME_MOV,
    MIME_MP3,
    MIME_MP4,
    MIME_PNG,
    MIME_WAV,
    MIME_WEBM,
    MIME_ZIP,
)
from app.core.exceptions import InvalidParametersError, UnsupportedConversionError
from app.engines.base import (
    BaseProcessingEngine,
    DependencyStatusInfo,
    EngineExecutionInput,
    EngineExecutionOutput,
    OperationSpec,
    ParameterDefinition,
)
from app.engines.images.operations import parse_rgb_background
from app.engines.media.discovery import discover_ffmpeg, discover_ffprobe
from app.engines.media.operations import MediaOperations
from app.engines.media.probe import parse_media_timestamp

_OUTPUT_MIME_BY_FORMAT: dict[str, str] = {
    "mp4": MIME_MP4,
    "mov": MIME_MOV,
    "mkv": MIME_MKV,
    "webm": MIME_WEBM,
    "mp3": MIME_MP3,
    "wav": MIME_WAV,
    "aac": MIME_AAC,
    "jpg": MIME_JPEG,
    "png": MIME_PNG,
    "gif": MIME_GIF,
    "zip": MIME_ZIP,
    "json": MIME_JSON,
}

_VALID_WAV_SAMPLE_RATES = frozenset({8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000, 96000})


class MediaProcessingEngine(BaseProcessingEngine):
    """Modular FFmpeg/FFprobe media processing engine with process isolation and output validation."""

    name = "media"
    category = FileCategory.VIDEO

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._ops = MediaOperations(settings)

        self._specs: list[OperationSpec] = [
            # A. Video Conversion
            OperationSpec(
                operation="mp4_to_webm",
                label="Convert MP4 to WebM",
                description="Transcode an MP4 video into WebM (VP9 video + Opus audio when audio is present).",
                engine=self.name,
                category=FileCategory.VIDEO,
                input_formats=("mp4",),
                output_format="webm",
                required_dependencies=("ffmpeg",),
                resource_tier="heavy",
                parameters=(
                    ParameterDefinition(
                        name="crf",
                        type="integer",
                        required=False,
                        default=32,
                        description="VP9 constant quality CRF (15 highest quality to 55 smallest size).",
                    ),
                    ParameterDefinition(
                        name="audio_bitrate_kbps",
                        type="integer",
                        required=False,
                        default=128,
                        description="Opus audio bitrate in kbps (64 to 320).",
                    ),
                ),
                caveats="Lossy VP9/Opus transcoding; preserves input dimensions unless source width/height is odd.",
            ),
            OperationSpec(
                operation="mov_to_mp4",
                label="Convert MOV to MP4",
                description="Convert a QuickTime (.mov) video into MP4 (H.264 + AAC with faststart metadata).",
                engine=self.name,
                category=FileCategory.VIDEO,
                input_formats=("mov",),
                output_format="mp4",
                required_dependencies=("ffmpeg",),
                resource_tier="heavy",
                parameters=(
                    ParameterDefinition(
                        name="crf",
                        type="integer",
                        required=False,
                        default=23,
                        description="H.264 constant rate factor CRF (16 highest quality to 35 smallest size).",
                    ),
                    ParameterDefinition(
                        name="audio_bitrate_kbps",
                        type="integer",
                        required=False,
                        default=192,
                        description="AAC audio bitrate in kbps (64 to 320).",
                    ),
                ),
            ),
            # B. Video Compression
            OperationSpec(
                operation="video_compress",
                label="Compress Video",
                description="Compress video using configurable profiles, optional resolution cap, bitrate cap, and audio preservation.",
                engine=self.name,
                category=FileCategory.VIDEO,
                input_formats=("mp4", "mov", "mkv", "webm"),
                output_format="same_as_input",
                required_dependencies=("ffmpeg",),
                resource_tier="heavy",
                parameters=(
                    ParameterDefinition(
                        name="profile",
                        type="string",
                        required=False,
                        default="medium",
                        description="Compression profile ('low' light compression, 'medium' balanced, 'high' smaller file).",
                        options=("low", "medium", "high"),
                    ),
                    ParameterDefinition(
                        name="target_bitrate_kbps",
                        type="integer",
                        required=False,
                        default=None,
                        description="Optional video maxrate cap in kbps (100 to max_video_bitrate_kbps).",
                    ),
                    ParameterDefinition(
                        name="max_width",
                        type="integer",
                        required=False,
                        default=None,
                        description="Optional maximum width in pixels (preserves aspect ratio; never upscales).",
                    ),
                    ParameterDefinition(
                        name="max_height",
                        type="integer",
                        required=False,
                        default=None,
                        description="Optional maximum height in pixels (preserves aspect ratio; never upscales).",
                    ),
                    ParameterDefinition(
                        name="preserve_audio",
                        type="boolean",
                        required=False,
                        default=True,
                        description="Keep audio track unless explicitly disabled.",
                    ),
                ),
                caveats=(
                    "Lossy video compression reduces visual and audio fidelity to save size. "
                    "When dimensions and audio are unchanged, original bytes are preserved if re-encoding increases size."
                ),
            ),
            # C. Video Trimming
            OperationSpec(
                operation="video_trim",
                label="Trim Video",
                description="Cut a frame-accurate video segment using validated start_time and end_time or duration.",
                engine=self.name,
                category=FileCategory.VIDEO,
                input_formats=("mp4", "mov", "mkv", "webm"),
                output_format="same_as_input",
                required_dependencies=("ffmpeg",),
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(
                        name="start_time",
                        type="string",
                        required=False,
                        default="0",
                        description="Segment start timestamp (seconds or MM:SS / HH:MM:SS).",
                    ),
                    ParameterDefinition(
                        name="end_time",
                        type="string",
                        required=False,
                        default=None,
                        description="Segment end timestamp (mutually exclusive with duration).",
                    ),
                    ParameterDefinition(
                        name="duration",
                        type="string",
                        required=False,
                        default=None,
                        description="Segment duration in seconds or HH:MM:SS (mutually exclusive with end_time).",
                    ),
                ),
            ),
            # D. Audio Extraction
            OperationSpec(
                operation="video_to_mp3",
                label="Extract Audio to MP3",
                description="Extract audio track from supported video files and export as MP3.",
                engine=self.name,
                category=FileCategory.VIDEO,
                input_formats=("mp4", "mov", "mkv", "webm"),
                output_format="mp3",
                required_dependencies=("ffmpeg",),
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(
                        name="bitrate_kbps",
                        type="integer",
                        required=False,
                        default=192,
                        description="Output MP3 audio bitrate in kbps (64 to 320).",
                    ),
                ),
            ),
            # E. Thumbnail Extraction
            OperationSpec(
                operation="video_thumbnail",
                label="Extract Video Thumbnail",
                description="Capture a single frame from a video at a chosen timestamp as JPG or PNG.",
                engine=self.name,
                category=FileCategory.VIDEO,
                input_formats=("mp4", "mov", "mkv", "webm"),
                output_format="jpg",
                required_dependencies=("ffmpeg",),
                resource_tier="light",
                parameters=(
                    ParameterDefinition(
                        name="timestamp_seconds",
                        type="string",
                        required=False,
                        default="0",
                        description="Capture timestamp in seconds or MM:SS / HH:MM:SS.",
                    ),
                    ParameterDefinition(
                        name="output_format",
                        type="string",
                        required=False,
                        default="jpg",
                        description="Thumbnail image format ('jpg' or 'png').",
                        options=("jpg", "png"),
                    ),
                    ParameterDefinition(
                        name="quality",
                        type="integer",
                        required=False,
                        default=90,
                        description="JPEG quality (1 to 100; ignored for lossless PNG).",
                    ),
                ),
            ),
            # F. Video Metadata
            OperationSpec(
                operation="video_metadata",
                label="Inspect Video Metadata",
                description="Extract duration, dimensions, FPS, video/audio codecs, bitrate, container, and streams via FFprobe.",
                engine=self.name,
                category=FileCategory.VIDEO,
                input_formats=("mp4", "mov", "mkv", "webm"),
                output_format="json",
                required_dependencies=("ffmpeg",),
                resource_tier="light",
            ),
            # A. Audio Conversion
            OperationSpec(
                operation="wav_to_mp3",
                label="Convert WAV to MP3",
                description="Encode uncompressed WAV audio to MP3 preserving sample rate and channels.",
                engine=self.name,
                category=FileCategory.AUDIO,
                input_formats=("wav",),
                output_format="mp3",
                required_dependencies=("ffmpeg",),
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(
                        name="bitrate_kbps",
                        type="integer",
                        required=False,
                        default=192,
                        description="Target MP3 bitrate in kbps (64 to 320).",
                    ),
                ),
            ),
            OperationSpec(
                operation="mp3_to_wav",
                label="Convert MP3 to WAV",
                description="Decode MP3 audio into uncompressed 16-bit PCM WAV.",
                engine=self.name,
                category=FileCategory.AUDIO,
                input_formats=("mp3",),
                output_format="wav",
                required_dependencies=("ffmpeg",),
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(
                        name="sample_rate",
                        type="integer",
                        required=False,
                        default=None,
                        description="Optional output sample rate in Hz (default preserves source sample rate).",
                    ),
                ),
            ),
            OperationSpec(
                operation="m4a_to_mp3",
                label="Convert M4A / AAC to MP3",
                description="Convert M4A/AAC audio files to MP3 preserving sample rate and channels.",
                engine=self.name,
                category=FileCategory.AUDIO,
                input_formats=("aac",),
                output_format="mp3",
                required_dependencies=("ffmpeg",),
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(
                        name="bitrate_kbps",
                        type="integer",
                        required=False,
                        default=192,
                        description="Target MP3 bitrate in kbps (64 to 320).",
                    ),
                ),
            ),
            # B. Audio Compression
            OperationSpec(
                operation="audio_compress",
                label="Compress Audio",
                description="Compress MP3 or M4A/AAC audio with configurable bitrate/quality while preserving sample rate and channels.",
                engine=self.name,
                category=FileCategory.AUDIO,
                input_formats=("mp3", "aac"),
                output_format="same_as_input",
                required_dependencies=("ffmpeg",),
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(
                        name="quality",
                        type="string",
                        required=False,
                        default="medium",
                        description="Audio compression preset ('low' ~192k, 'medium' ~128k, 'high' ~96k).",
                        options=("low", "medium", "high"),
                    ),
                    ParameterDefinition(
                        name="bitrate_kbps",
                        type="integer",
                        required=False,
                        default=None,
                        description="Explicit target bitrate in kbps (32 to 320; overrides quality preset).",
                    ),
                ),
                caveats=(
                    "Lossy re-encoding can reduce fidelity. Original audio bytes are preserved if target bitrate "
                    "meets/exceeds source bitrate or re-encoding increases size."
                ),
            ),
            # C. Audio Metadata
            OperationSpec(
                operation="audio_metadata",
                label="Inspect Audio Metadata",
                description="Extract duration, codec, bitrate, sample rate, channels, channel layout, container, and file size.",
                engine=self.name,
                category=FileCategory.AUDIO,
                input_formats=("mp3", "wav", "aac"),
                output_format="json",
                required_dependencies=("ffmpeg",),
                resource_tier="light",
            ),
            # G. Expanded Video & Audio Utilities
            OperationSpec(
                operation="video_to_gif",
                label="Convert Video to GIF",
                description="Create an animated GIF from a video clip using a palette-optimized FFmpeg pipeline.",
                engine=self.name,
                category=FileCategory.VIDEO,
                input_formats=("mp4", "mov", "mkv", "webm"),
                output_format="gif",
                required_dependencies=("ffmpeg",),
                resource_tier="heavy",
                parameters=(
                    ParameterDefinition(
                        name="start_time",
                        type="string",
                        required=False,
                        default="0",
                        description="Start timestamp in seconds or MM:SS / HH:MM:SS.",
                    ),
                    ParameterDefinition(
                        name="duration",
                        type="number",
                        required=False,
                        default=None,
                        description="GIF clip duration in seconds (0.1 to 30; defaults to up to 5s).",
                    ),
                    ParameterDefinition(
                        name="fps",
                        type="integer",
                        required=False,
                        default=10,
                        description="Output frame rate (5 to 20 FPS).",
                    ),
                    ParameterDefinition(
                        name="max_width",
                        type="integer",
                        required=False,
                        default=480,
                        description="Maximum GIF width in pixels preserving aspect ratio (120 to 800).",
                    ),
                    ParameterDefinition(
                        name="loop_count",
                        type="integer",
                        required=False,
                        default=0,
                        description="Animation loop count (0 = infinite loop).",
                    ),
                ),
            ),
            OperationSpec(
                operation="video_mute",
                label="Mute Video",
                description="Strip the audio track from a video without re-encoding the video stream.",
                engine=self.name,
                category=FileCategory.VIDEO,
                input_formats=("mp4", "mov", "mkv", "webm"),
                output_format="same_as_input",
                required_dependencies=("ffmpeg",),
                resource_tier="light",
            ),
            OperationSpec(
                operation="video_resize",
                label="Resize Video Resolution",
                description="Scale video dimensions using Lanczos filtering while keeping audio intact.",
                engine=self.name,
                category=FileCategory.VIDEO,
                input_formats=("mp4", "mov", "mkv", "webm"),
                output_format="same_as_input",
                required_dependencies=("ffmpeg",),
                resource_tier="heavy",
                parameters=(
                    ParameterDefinition(
                        name="width",
                        type="integer",
                        required=False,
                        default=None,
                        description="Target width in pixels (rounded to even).",
                    ),
                    ParameterDefinition(
                        name="height",
                        type="integer",
                        required=False,
                        default=None,
                        description="Target height in pixels (rounded to even).",
                    ),
                    ParameterDefinition(
                        name="maintain_aspect_ratio",
                        type="boolean",
                        required=False,
                        default=True,
                        description="Preserve original aspect ratio when computing dimensions.",
                    ),
                    ParameterDefinition(
                        name="crf",
                        type="integer",
                        required=False,
                        default=None,
                        description="Optional encoding quality CRF (16 to 45).",
                    ),
                ),
            ),
            OperationSpec(
                operation="video_watermark",
                label="Add Text Watermark to Video",
                description="Composite a customizable text watermark overlay onto all frames of a video.",
                engine=self.name,
                category=FileCategory.VIDEO,
                input_formats=("mp4", "mov", "mkv", "webm"),
                output_format="same_as_input",
                required_dependencies=("ffmpeg",),
                resource_tier="heavy",
                parameters=(
                    ParameterDefinition(
                        name="text",
                        type="string",
                        required=True,
                        default="Utility Workspace",
                        description="Watermark text (1 to 120 characters).",
                    ),
                    ParameterDefinition(
                        name="position",
                        type="string",
                        required=False,
                        default="bottom_right",
                        description="Watermark placement on the video frame.",
                        options=("bottom_right", "bottom_left", "top_right", "top_left", "center", "tile"),
                    ),
                    ParameterDefinition(
                        name="opacity",
                        type="number",
                        required=False,
                        default=0.45,
                        description="Watermark opacity (0.05 to 1.0).",
                    ),
                    ParameterDefinition(
                        name="font_size",
                        type="integer",
                        required=False,
                        default=32,
                        description="Text font size in pixels (10 to 200).",
                    ),
                    ParameterDefinition(
                        name="color",
                        type="string",
                        required=False,
                        default="#FFFFFF",
                        description="Watermark text color (hex e.g. '#FFFFFF' or color name).",
                    ),
                ),
            ),
            OperationSpec(
                operation="video_merge",
                label="Merge Videos",
                description="Concatenate multiple uploaded video clips sequentially into a single MP4.",
                engine=self.name,
                category=FileCategory.VIDEO,
                input_formats=("mp4", "mov", "mkv", "webm"),
                output_format="mp4",
                required_dependencies=("ffmpeg",),
                resource_tier="heavy",
                supports_multiple_inputs=True,
                min_inputs=2,
                max_inputs=self._settings.max_media_merge_files,
                parameters=(
                    ParameterDefinition(
                        name="target_width",
                        type="integer",
                        required=False,
                        default=None,
                        description="Optional uniform output width in pixels.",
                    ),
                    ParameterDefinition(
                        name="target_height",
                        type="integer",
                        required=False,
                        default=None,
                        description="Optional uniform output height in pixels.",
                    ),
                    ParameterDefinition(
                        name="crf",
                        type="integer",
                        required=False,
                        default=23,
                        description="H.264 output quality CRF (16 to 35).",
                    ),
                ),
            ),
            OperationSpec(
                operation="video_extract_frames",
                label="Extract Video Frames to ZIP",
                description="Sample evenly spaced frames from a video and bundle them into a ZIP archive.",
                engine=self.name,
                category=FileCategory.VIDEO,
                input_formats=("mp4", "mov", "mkv", "webm"),
                output_format="zip",
                required_dependencies=("ffmpeg",),
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(
                        name="interval_seconds",
                        type="number",
                        required=False,
                        default=1.0,
                        description="Seconds between extracted frames (0.25 to 60.0).",
                    ),
                    ParameterDefinition(
                        name="frame_format",
                        type="string",
                        required=False,
                        default="jpg",
                        description="Image format for extracted frames ('jpg' or 'png').",
                        options=("jpg", "png"),
                    ),
                    ParameterDefinition(
                        name="quality",
                        type="integer",
                        required=False,
                        default=90,
                        description="JPEG quality (1 to 100; ignored for PNG).",
                    ),
                    ParameterDefinition(
                        name="max_frames",
                        type="integer",
                        required=False,
                        default=10,
                        description="Maximum number of frames to extract (1 to 30).",
                    ),
                ),
            ),
            OperationSpec(
                operation="audio_trim",
                label="Trim Audio",
                description="Extract a time-bounded audio segment by start_time and end_time or duration.",
                engine=self.name,
                category=FileCategory.AUDIO,
                input_formats=("mp3", "wav", "aac"),
                output_format="same_as_input",
                required_dependencies=("ffmpeg",),
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(
                        name="start_time",
                        type="string",
                        required=False,
                        default="0",
                        description="Start time in seconds or MM:SS / HH:MM:SS format.",
                    ),
                    ParameterDefinition(
                        name="end_time",
                        type="string",
                        required=False,
                        default=None,
                        description="End time (provide either end_time or duration, not both).",
                    ),
                    ParameterDefinition(
                        name="duration",
                        type="string",
                        required=False,
                        default=None,
                        description="Segment length from start_time.",
                    ),
                ),
            ),
            OperationSpec(
                operation="audio_merge",
                label="Merge Audio Tracks",
                description="Join multiple uploaded audio files sequentially into MP3 or WAV.",
                engine=self.name,
                category=FileCategory.AUDIO,
                input_formats=("mp3", "wav", "aac"),
                output_format="mp3",
                required_dependencies=("ffmpeg",),
                resource_tier="standard",
                supports_multiple_inputs=True,
                min_inputs=2,
                max_inputs=self._settings.max_media_merge_files,
                parameters=(
                    ParameterDefinition(
                        name="output_format",
                        type="string",
                        required=False,
                        default="mp3",
                        description="Merged audio container ('mp3' or 'wav').",
                        options=("mp3", "wav"),
                    ),
                    ParameterDefinition(
                        name="bitrate_kbps",
                        type="integer",
                        required=False,
                        default=192,
                        description="MP3 target bitrate in kbps (64 to 320).",
                    ),
                ),
            ),
            OperationSpec(
                operation="audio_volume",
                label="Adjust Audio Volume",
                description="Amplify or attenuate audio loudness by percentage (volume_percent) or decibels (gain_db).",
                engine=self.name,
                category=FileCategory.AUDIO,
                input_formats=("mp3", "wav", "aac"),
                output_format="same_as_input",
                required_dependencies=("ffmpeg",),
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(
                        name="volume_percent",
                        type="number",
                        required=False,
                        default=None,
                        description="Relative volume percentage (10 to 400; e.g. 150 boosts by 50%).",
                    ),
                    ParameterDefinition(
                        name="gain_db",
                        type="number",
                        required=False,
                        default=None,
                        description="Relative loudness change in dB (-30.0 to 20.0; alternative to volume_percent).",
                    ),
                ),
            ),
            OperationSpec(
                operation="audio_speed",
                label="Adjust Audio Speed",
                description="Change audio playback speed using FFmpeg atempo (0.5x to 2.0x) preserving pitch.",
                engine=self.name,
                category=FileCategory.AUDIO,
                input_formats=("mp3", "wav", "aac"),
                output_format="same_as_input",
                required_dependencies=("ffmpeg",),
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(
                        name="speed",
                        type="number",
                        required=False,
                        default=1.25,
                        description="Playback speed multiplier (0.5 to 2.0).",
                    ),
                ),
            ),
        ]

    def discover_ffmpeg(self) -> Path | None:
        return discover_ffmpeg(self._settings)

    def discover_ffprobe(self) -> Path | None:
        return discover_ffprobe(self._settings)

    def list_operations(self) -> list[OperationSpec]:
        return list(self._specs)

    def check_dependencies(self) -> dict[str, DependencyStatusInfo]:
        ffmpeg = self.discover_ffmpeg()
        ffprobe = self.discover_ffprobe()
        both_ready = ffmpeg is not None and ffprobe is not None

        if both_ready:
            details = f"FFmpeg and FFprobe executables discovered ({ffmpeg.name}, {ffprobe.name})."
        elif ffmpeg is None and self._settings.ffmpeg_path:
            details = (
                "Configured FFMPEG_PATH does not point to a valid FFmpeg executable; "
                "clear FFMPEG_PATH to auto-discover or provide a valid binary/directory path."
            )
        elif ffprobe is None and self._settings.ffprobe_path:
            details = (
                "Configured FFPROBE_PATH does not point to a valid FFprobe executable; "
                "clear FFPROBE_PATH to auto-discover or provide a valid binary/directory path."
            )
        elif ffmpeg is not None and ffprobe is None:
            details = f"FFmpeg discovered ({ffmpeg.name}), but FFprobe executable was not found."
        else:
            details = "FFmpeg/FFprobe executables were not found; install FFmpeg to enable media processing."

        return {
            "ffmpeg": DependencyStatusInfo(
                name="ffmpeg",
                available=both_ready,
                required_for=[spec.operation for spec in self._specs],
                details=details,
                executable_found=both_ready,
            )
        }

    @staticmethod
    def _validate_trim_params(params: dict[str, Any], meta: dict[str, Any]) -> dict[str, Any]:
        raw_start = params.get("start_time", 0)
        start_sec = parse_media_timestamp(raw_start, field_name="start_time")

        raw_end = params.get("end_time")
        raw_dur = params.get("duration")
        has_end = raw_end not in (None, "")
        has_dur = raw_dur not in (None, "")
        if has_end and has_dur:
            raise InvalidParametersError("Provide either 'end_time' or 'duration', not both.")
        if not has_end and not has_dur:
            raise InvalidParametersError("Provide either 'end_time' or 'duration' for trimming.")

        end_sec = parse_media_timestamp(raw_end, field_name="end_time") if has_end else None
        dur_sec = parse_media_timestamp(raw_dur, field_name="duration") if has_dur else None

        if end_sec is not None and end_sec <= start_sec:
            raise InvalidParametersError("Parameter 'end_time' must be strictly greater than 'start_time'.")
        if dur_sec is not None and dur_sec <= 0:
            raise InvalidParametersError("Parameter 'duration' must be greater than 0.")

        total_dur = meta.get("duration_seconds")
        if isinstance(total_dur, (int, float)) and total_dur > 0:
            if start_sec >= total_dur:
                raise InvalidParametersError(
                    f"Trim start_time ({start_sec}s) exceeds media duration ({total_dur:.2f}s)."
                )
            if end_sec is not None and end_sec > total_dur + 0.05:
                raise InvalidParametersError(
                    f"Trim end_time ({end_sec}s) exceeds media duration ({total_dur:.2f}s)."
                )
            if dur_sec is not None and (start_sec + dur_sec) > total_dur + 0.05:
                raise InvalidParametersError(
                    f"Trim window ({start_sec}s + {dur_sec}s) exceeds media duration ({total_dur:.2f}s)."
                )

        return {"start_time": start_sec, "end_time": end_sec, "duration": dur_sec}

    def validate_parameters(
        self,
        operation: str,
        parameters: dict[str, Any],
        input_metadata: dict[str, Any] | None = None,
        additional_input_count: int = 0,
    ) -> dict[str, Any]:
        spec_map = {s.operation: s for s in self._specs}
        spec = spec_map.get(operation)
        if spec is None or not spec.implemented:
            raise UnsupportedConversionError(
                f"Media operation '{operation}' is planned for a future release and is not yet active."
            )

        params = dict(parameters or {})
        meta = input_metadata or {}
        max_audio_kbps = min(320, self._settings.max_audio_bitrate_kbps)

        if operation == "mp4_to_webm":
            crf = self._parse_int(params.get("crf", 32), "crf")
            if crf < 15 or crf > 55:
                raise InvalidParametersError("Parameter 'crf' for WebM must be between 15 and 55.")
            audio_kbps = self._parse_int(params.get("audio_bitrate_kbps", 128), "audio_bitrate_kbps")
            if audio_kbps < 64 or audio_kbps > max_audio_kbps:
                raise InvalidParametersError(f"Parameter 'audio_bitrate_kbps' must be between 64 and {max_audio_kbps}.")
            return {"crf": crf, "audio_bitrate_kbps": audio_kbps}

        if operation == "mov_to_mp4":
            crf = self._parse_int(params.get("crf", 23), "crf")
            if crf < 16 or crf > 35:
                raise InvalidParametersError("Parameter 'crf' for MP4 must be between 16 and 35.")
            audio_kbps = self._parse_int(params.get("audio_bitrate_kbps", 192), "audio_bitrate_kbps")
            if audio_kbps < 64 or audio_kbps > max_audio_kbps:
                raise InvalidParametersError(f"Parameter 'audio_bitrate_kbps' must be between 64 and {max_audio_kbps}.")
            return {"crf": crf, "audio_bitrate_kbps": audio_kbps}

        if operation == "video_compress":
            profile = str(params.get("profile") or "medium").lower().strip()
            if profile not in {"low", "medium", "high"}:
                raise InvalidParametersError("Parameter 'profile' must be 'low', 'medium', or 'high'.")

            raw_br = params.get("target_bitrate_kbps")
            target_br = self._parse_int(raw_br, "target_bitrate_kbps") if raw_br not in (None, "") else None
            if target_br is not None and (target_br < 100 or target_br > self._settings.max_video_bitrate_kbps):
                raise InvalidParametersError(
                    f"Parameter 'target_bitrate_kbps' must be between 100 and {self._settings.max_video_bitrate_kbps}."
                )

            raw_w = params.get("max_width")
            raw_h = params.get("max_height")
            max_w = self._parse_int(raw_w, "max_width") if raw_w not in (None, "") else None
            max_h = self._parse_int(raw_h, "max_height") if raw_h not in (None, "") else None
            if max_w is not None and (max_w < 16 or max_w > self._settings.max_media_dimension):
                raise InvalidParametersError(
                    f"Parameter 'max_width' must be between 16 and {self._settings.max_media_dimension}."
                )
            if max_h is not None and (max_h < 16 or max_h > self._settings.max_media_dimension):
                raise InvalidParametersError(
                    f"Parameter 'max_height' must be between 16 and {self._settings.max_media_dimension}."
                )

            preserve_audio = self._parse_bool(params.get("preserve_audio"), True)
            return {
                "profile": profile,
                "target_bitrate_kbps": target_br,
                "max_width": max_w,
                "max_height": max_h,
                "preserve_audio": preserve_audio,
            }

        if operation in {"video_trim", "audio_trim"}:
            return self._validate_trim_params(params, meta)

        if operation == "video_to_mp3":
            if meta and meta.get("has_audio") is False:
                raise InvalidParametersError("This video file does not contain an audio track to extract.")
            bitrate_kbps = self._parse_int(params.get("bitrate_kbps", 192), "bitrate_kbps")
            if bitrate_kbps < 64 or bitrate_kbps > max_audio_kbps:
                raise InvalidParametersError(f"Parameter 'bitrate_kbps' must be between 64 and {max_audio_kbps}.")
            return {"bitrate_kbps": bitrate_kbps}

        if operation == "video_thumbnail":
            raw_ts = params.get("timestamp_seconds", 0)
            ts = parse_media_timestamp(raw_ts, field_name="timestamp_seconds")
            total_dur = meta.get("duration_seconds")
            if isinstance(total_dur, (int, float)) and total_dur > 0 and ts >= total_dur:
                raise InvalidParametersError(
                    f"Thumbnail timestamp ({ts}s) must be less than video duration ({total_dur:.2f}s)."
                )
            out_fmt = str(params.get("output_format") or "jpg").lower().strip()
            if out_fmt not in {"jpg", "png"}:
                raise InvalidParametersError("Parameter 'output_format' must be 'jpg' or 'png'.")
            quality = self._parse_int(params.get("quality", 90), "quality")
            if quality < 1 or quality > 100:
                raise InvalidParametersError("Parameter 'quality' must be between 1 and 100.")
            return {"timestamp_seconds": ts, "output_format": out_fmt, "quality": quality}

        if operation in {"wav_to_mp3", "m4a_to_mp3"}:
            bitrate_kbps = self._parse_int(params.get("bitrate_kbps", 192), "bitrate_kbps")
            if bitrate_kbps < 64 or bitrate_kbps > max_audio_kbps:
                raise InvalidParametersError(f"Parameter 'bitrate_kbps' must be between 64 and {max_audio_kbps}.")
            return {"bitrate_kbps": bitrate_kbps}

        if operation == "mp3_to_wav":
            raw_sr = params.get("sample_rate")
            sample_rate = self._parse_int(raw_sr, "sample_rate") if raw_sr not in (None, "") else None
            if sample_rate is not None and sample_rate not in _VALID_WAV_SAMPLE_RATES:
                raise InvalidParametersError(
                    f"Unsupported sample_rate '{sample_rate}'. Allowed: {sorted(_VALID_WAV_SAMPLE_RATES)}."
                )
            return {"sample_rate": sample_rate}

        if operation == "audio_compress":
            quality = str(params.get("quality") or "medium").lower().strip()
            if quality not in {"low", "medium", "high"}:
                raise InvalidParametersError("Parameter 'quality' must be 'low', 'medium', or 'high'.")
            raw_br = params.get("bitrate_kbps")
            bitrate_kbps = self._parse_int(raw_br, "bitrate_kbps") if raw_br not in (None, "") else None
            if bitrate_kbps is not None and (bitrate_kbps < 32 or bitrate_kbps > max_audio_kbps):
                raise InvalidParametersError(f"Parameter 'bitrate_kbps' must be between 32 and {max_audio_kbps}.")
            return {"quality": quality, "bitrate_kbps": bitrate_kbps}

        if operation == "video_to_gif":
            start_sec = parse_media_timestamp(params.get("start_time", 0), field_name="start_time")
            raw_dur = params.get("duration")
            dur = self._parse_float(raw_dur, "duration") if raw_dur not in (None, "") else None
            if dur is not None and (dur < 0.1 or dur > self._settings.max_gif_duration_seconds):
                raise InvalidParametersError(
                    f"Parameter 'duration' must be between 0.1 and {self._settings.max_gif_duration_seconds} seconds."
                )
            total_dur = meta.get("duration_seconds")
            if isinstance(total_dur, (int, float)) and total_dur > 0:
                if start_sec >= total_dur:
                    raise InvalidParametersError(
                        f"GIF start_time ({start_sec}s) exceeds video duration ({total_dur:.2f}s)."
                    )
                if dur is not None and (start_sec + dur) > total_dur + 0.05:
                    raise InvalidParametersError(
                        f"GIF clip window ({start_sec}s + {dur}s) exceeds video duration ({total_dur:.2f}s)."
                    )
            fps = self._parse_int(params.get("fps", 10), "fps")
            if fps < 5 or fps > 20:
                raise InvalidParametersError("Parameter 'fps' must be between 5 and 20.")
            max_width = self._parse_int(params.get("max_width", 480), "max_width")
            if max_width < 120 or max_width > 800:
                raise InvalidParametersError("Parameter 'max_width' must be between 120 and 800.")
            loop_count = self._parse_int(params.get("loop_count", 0), "loop_count")
            if loop_count < 0 or loop_count > 100:
                raise InvalidParametersError("Parameter 'loop_count' must be between 0 and 100.")
            return {
                "start_time": start_sec,
                "duration": dur,
                "fps": fps,
                "max_width": max_width,
                "loop_count": loop_count,
            }

        if operation == "video_resize":
            raw_w = params.get("width")
            raw_h = params.get("height")
            width = self._parse_int(raw_w, "width") if raw_w not in (None, "") else None
            height = self._parse_int(raw_h, "height") if raw_h not in (None, "") else None
            maintain = self._parse_bool(params.get("maintain_aspect_ratio"), True)
            if width is None and height is None:
                raise InvalidParametersError("Provide at least 'width' or 'height' to resize video.")
            if not maintain and (width is None or height is None):
                raise InvalidParametersError(
                    "Both 'width' and 'height' are required when maintain_aspect_ratio is false."
                )
            max_dim = self._settings.max_media_dimension
            if width is not None and (width < 16 or width > max_dim):
                raise InvalidParametersError(f"Parameter 'width' must be between 16 and {max_dim}.")
            if height is not None and (height < 16 or height > max_dim):
                raise InvalidParametersError(f"Parameter 'height' must be between 16 and {max_dim}.")
            raw_crf = params.get("crf")
            crf = self._parse_int(raw_crf, "crf") if raw_crf not in (None, "") else None
            if crf is not None and (crf < 16 or crf > 45):
                raise InvalidParametersError("Parameter 'crf' must be between 16 and 45.")
            return {
                "width": width,
                "height": height,
                "maintain_aspect_ratio": maintain,
                "crf": crf,
            }

        if operation == "video_watermark":
            text = str(params.get("text") or "").strip()
            if not text or len(text) > 120:
                raise InvalidParametersError("Parameter 'text' is required and must be 1 to 120 characters.")
            position = str(params.get("position") or "bottom_right").lower().strip()
            if position not in {"bottom_right", "bottom_left", "top_right", "top_left", "center", "tile"}:
                raise InvalidParametersError(
                    "Parameter 'position' must be one of: bottom_right, bottom_left, top_right, top_left, center, tile."
                )
            opacity = self._parse_float(params.get("opacity", 0.45), "opacity")
            if opacity < 0.05 or opacity > 1.0:
                raise InvalidParametersError("Parameter 'opacity' must be between 0.05 and 1.0.")
            font_size = self._parse_int(params.get("font_size", 32), "font_size")
            if font_size < 10 or font_size > 200:
                raise InvalidParametersError("Parameter 'font_size' must be between 10 and 200.")
            color = str(params.get("color") or "#FFFFFF").strip()
            parse_rgb_background(color)
            return {
                "text": text,
                "position": position,
                "opacity": opacity,
                "font_size": font_size,
                "color": color,
            }

        if operation == "video_merge":
            if additional_input_count < 1:
                raise InvalidParametersError("Merging videos requires at least 2 uploaded video files.")
            total_clips = 1 + additional_input_count
            if total_clips > self._settings.max_media_merge_files:
                raise InvalidParametersError(
                    f"Video merge supports at most {self._settings.max_media_merge_files} files per job."
                )
            raw_w = params.get("target_width")
            raw_h = params.get("target_height")
            tw = self._parse_int(raw_w, "target_width") if raw_w not in (None, "") else None
            th = self._parse_int(raw_h, "target_height") if raw_h not in (None, "") else None
            max_dim = self._settings.max_media_dimension
            if tw is not None and (tw < 64 or tw > max_dim):
                raise InvalidParametersError(f"Parameter 'target_width' must be between 64 and {max_dim}.")
            if th is not None and (th < 64 or th > max_dim):
                raise InvalidParametersError(f"Parameter 'target_height' must be between 64 and {max_dim}.")
            crf = self._parse_int(params.get("crf", 23), "crf")
            if crf < 16 or crf > 35:
                raise InvalidParametersError("Parameter 'crf' must be between 16 and 35.")
            return {"target_width": tw, "target_height": th, "crf": crf}

        if operation == "video_extract_frames":
            interval = self._parse_float(params.get("interval_seconds", 1.0), "interval_seconds")
            if interval < 0.25 or interval > 60.0:
                raise InvalidParametersError("Parameter 'interval_seconds' must be between 0.25 and 60.0.")
            raw_fmt = params.get("frame_format") or params.get("output_format") or "jpg"
            frame_fmt = str(raw_fmt).lower().strip()
            if frame_fmt not in {"jpg", "png"}:
                raise InvalidParametersError("Parameter 'frame_format' must be 'jpg' or 'png'.")
            quality = self._parse_int(params.get("quality", 90), "quality")
            if quality < 1 or quality > 100:
                raise InvalidParametersError("Parameter 'quality' must be between 1 and 100.")
            max_frames = self._parse_int(params.get("max_frames", 10), "max_frames")
            if max_frames < 1 or max_frames > self._settings.max_video_extract_frames:
                raise InvalidParametersError(
                    f"Parameter 'max_frames' must be between 1 and {self._settings.max_video_extract_frames}."
                )
            return {
                "interval_seconds": interval,
                "frame_format": frame_fmt,
                "quality": quality,
                "max_frames": max_frames,
            }

        if operation == "audio_merge":
            if additional_input_count < 1:
                raise InvalidParametersError("Merging audio requires at least 2 uploaded audio files.")
            total_tracks = 1 + additional_input_count
            if total_tracks > self._settings.max_media_merge_files:
                raise InvalidParametersError(
                    f"Audio merge supports at most {self._settings.max_media_merge_files} files per job."
                )
            out_fmt = str(params.get("output_format") or "mp3").lower().strip()
            if out_fmt not in {"mp3", "wav"}:
                raise InvalidParametersError("Parameter 'output_format' must be 'mp3' or 'wav'.")
            bitrate_kbps = self._parse_int(params.get("bitrate_kbps", 192), "bitrate_kbps")
            if bitrate_kbps < 64 or bitrate_kbps > max_audio_kbps:
                raise InvalidParametersError(f"Parameter 'bitrate_kbps' must be between 64 and {max_audio_kbps}.")
            return {"output_format": out_fmt, "bitrate_kbps": bitrate_kbps}

        if operation == "audio_volume":
            raw_pct = params.get("volume_percent")
            raw_db = params.get("gain_db")
            vol_pct = self._parse_float(raw_pct, "volume_percent") if raw_pct not in (None, "") else None
            gain_db = self._parse_float(raw_db, "gain_db") if raw_db not in (None, "") else None
            if vol_pct is not None and gain_db is not None:
                raise InvalidParametersError("Provide either 'volume_percent' or 'gain_db', not both.")
            if vol_pct is None and gain_db is None:
                raise InvalidParametersError("Provide either 'volume_percent' or 'gain_db'.")
            if vol_pct is not None and (vol_pct < 10.0 or vol_pct > 400.0):
                raise InvalidParametersError("Parameter 'volume_percent' must be between 10 and 400.")
            if gain_db is not None and (gain_db < -30.0 or gain_db > 20.0):
                raise InvalidParametersError("Parameter 'gain_db' must be between -30.0 and 20.0.")
            return {"volume_percent": vol_pct, "gain_db": gain_db}

        if operation == "audio_speed":
            speed = self._parse_float(params.get("speed", 1.25), "speed")
            if speed < 0.5 or speed > 2.0:
                raise InvalidParametersError("Parameter 'speed' must be between 0.5 and 2.0.")
            return {"speed": speed}

        return {}

    def execute(self, task: EngineExecutionInput) -> EngineExecutionOutput:
        op = task.operation
        p = task.parameters

        if op == "mp4_to_webm":
            out_path, meta = self._ops.convert_video(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                target_format="webm",
                crf=int(p.get("crf", 32)),
                audio_bitrate_kbps=int(p.get("audio_bitrate_kbps", 128)),
                progress_callback=task.progress_callback,
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="webm",
                output_mime=_OUTPUT_MIME_BY_FORMAT["webm"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "mov_to_mp4":
            out_path, meta = self._ops.convert_video(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                target_format="mp4",
                crf=int(p.get("crf", 23)),
                audio_bitrate_kbps=int(p.get("audio_bitrate_kbps", 192)),
                progress_callback=task.progress_callback,
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="mp4",
                output_mime=_OUTPUT_MIME_BY_FORMAT["mp4"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "video_compress":
            out_path, meta = self._ops.compress_video(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                source_format=task.primary_format,
                profile=str(p.get("profile", "medium")),
                target_bitrate_kbps=p.get("target_bitrate_kbps"),
                max_width=p.get("max_width"),
                max_height=p.get("max_height"),
                preserve_audio=bool(p.get("preserve_audio", True)),
                progress_callback=task.progress_callback,
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format=task.primary_format,
                output_mime=_OUTPUT_MIME_BY_FORMAT[task.primary_format],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "video_trim":
            out_path, meta = self._ops.trim_video(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                source_format=task.primary_format,
                start_time=float(p.get("start_time", 0.0)),
                end_time=float(p["end_time"]) if p.get("end_time") is not None else None,
                duration=float(p["duration"]) if p.get("duration") is not None else None,
                progress_callback=task.progress_callback,
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format=task.primary_format,
                output_mime=_OUTPUT_MIME_BY_FORMAT[task.primary_format],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "video_to_mp3":
            out_path, meta = self._ops.extract_audio_to_mp3(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                bitrate_kbps=int(p.get("bitrate_kbps", 192)),
                progress_callback=task.progress_callback,
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="mp3",
                output_mime=_OUTPUT_MIME_BY_FORMAT["mp3"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "video_thumbnail":
            out_fmt = str(p.get("output_format", "jpg")).lower()
            out_path, meta = self._ops.extract_thumbnail(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                timestamp_seconds=float(p.get("timestamp_seconds", 0.0)),
                output_format=out_fmt,
                quality=int(p.get("quality", 90)),
                progress_callback=task.progress_callback,
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format=out_fmt,
                output_mime=_OUTPUT_MIME_BY_FORMAT[out_fmt],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op in {"video_metadata", "audio_metadata"}:
            out_path, meta = self._ops.inspect_media_metadata(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                expect_video=(op == "video_metadata"),
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="json",
                output_mime=_OUTPUT_MIME_BY_FORMAT["json"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op in {"wav_to_mp3", "m4a_to_mp3"}:
            out_path, meta = self._ops.convert_audio(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                target_format="mp3",
                bitrate_kbps=int(p.get("bitrate_kbps", 192)),
                progress_callback=task.progress_callback,
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="mp3",
                output_mime=_OUTPUT_MIME_BY_FORMAT["mp3"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "mp3_to_wav":
            out_path, meta = self._ops.convert_audio(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                target_format="wav",
                sample_rate=p.get("sample_rate"),
                progress_callback=task.progress_callback,
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="wav",
                output_mime=_OUTPUT_MIME_BY_FORMAT["wav"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "audio_compress":
            out_path, meta = self._ops.compress_audio(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                source_format=task.primary_format,
                quality=str(p.get("quality", "medium")),
                bitrate_kbps=p.get("bitrate_kbps"),
                progress_callback=task.progress_callback,
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format=task.primary_format,
                output_mime=_OUTPUT_MIME_BY_FORMAT[task.primary_format],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "video_to_gif":
            out_path, meta = self._ops.video_to_gif(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                start_time=float(p.get("start_time", 0.0)),
                duration=float(p["duration"]) if p.get("duration") is not None else None,
                fps=int(p.get("fps", 10)),
                max_width=int(p.get("max_width", 480)),
                loop_count=int(p.get("loop_count", 0)),
                progress_callback=task.progress_callback,
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="gif",
                output_mime=_OUTPUT_MIME_BY_FORMAT["gif"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "video_mute":
            out_path, meta = self._ops.mute_video(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                source_format=task.primary_format,
                progress_callback=task.progress_callback,
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format=task.primary_format,
                output_mime=_OUTPUT_MIME_BY_FORMAT[task.primary_format],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "video_resize":
            out_path, meta = self._ops.resize_video(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                source_format=task.primary_format,
                width=p.get("width"),
                height=p.get("height"),
                maintain_aspect_ratio=bool(p.get("maintain_aspect_ratio", True)),
                crf=p.get("crf"),
                progress_callback=task.progress_callback,
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format=task.primary_format,
                output_mime=_OUTPUT_MIME_BY_FORMAT[task.primary_format],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "video_watermark":
            out_path, meta = self._ops.watermark_video(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                source_format=task.primary_format,
                text=str(p["text"]),
                position=str(p.get("position", "bottom_right")),
                opacity=float(p.get("opacity", 0.45)),
                font_size=int(p.get("font_size", 32)),
                color=str(p.get("color", "#FFFFFF")),
                progress_callback=task.progress_callback,
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format=task.primary_format,
                output_mime=_OUTPUT_MIME_BY_FORMAT[task.primary_format],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "video_merge":
            input_paths = [task.primary_input_path, *(item[0] for item in task.additional_inputs)]
            out_path, meta = self._ops.merge_videos(
                input_paths=input_paths,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                target_width=p.get("target_width"),
                target_height=p.get("target_height"),
                crf=int(p.get("crf", 23)),
                progress_callback=task.progress_callback,
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="mp4",
                output_mime=_OUTPUT_MIME_BY_FORMAT["mp4"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "video_extract_frames":
            out_path, meta = self._ops.extract_video_frames(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                interval_seconds=float(p.get("interval_seconds", 1.0)),
                output_format=str(p.get("frame_format", "jpg")),
                quality=int(p.get("quality", 90)),
                max_frames=int(p.get("max_frames", 10)),
                progress_callback=task.progress_callback,
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="zip",
                output_mime=_OUTPUT_MIME_BY_FORMAT["zip"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "audio_trim":
            out_path, meta = self._ops.trim_audio(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                source_format=task.primary_format,
                start_time=float(p.get("start_time", 0.0)),
                end_time=float(p["end_time"]) if p.get("end_time") is not None else None,
                duration=float(p["duration"]) if p.get("duration") is not None else None,
                progress_callback=task.progress_callback,
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format=task.primary_format,
                output_mime=_OUTPUT_MIME_BY_FORMAT[task.primary_format],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "audio_merge":
            out_fmt = str(p.get("output_format", "mp3")).lower()
            input_paths = [task.primary_input_path, *(item[0] for item in task.additional_inputs)]
            out_path, meta = self._ops.merge_audio(
                input_paths=input_paths,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                output_format=out_fmt,
                bitrate_kbps=int(p.get("bitrate_kbps", 192)),
                progress_callback=task.progress_callback,
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format=out_fmt,
                output_mime=_OUTPUT_MIME_BY_FORMAT[out_fmt],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "audio_volume":
            out_path, meta = self._ops.adjust_audio_volume(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                source_format=task.primary_format,
                volume_percent=float(p["volume_percent"]) if p.get("volume_percent") is not None else None,
                gain_db=float(p["gain_db"]) if p.get("gain_db") is not None else None,
                progress_callback=task.progress_callback,
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format=task.primary_format,
                output_mime=_OUTPUT_MIME_BY_FORMAT[task.primary_format],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "audio_speed":
            out_path, meta = self._ops.adjust_audio_speed(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                source_format=task.primary_format,
                speed=float(p.get("speed", 1.25)),
                progress_callback=task.progress_callback,
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format=task.primary_format,
                output_mime=_OUTPUT_MIME_BY_FORMAT[task.primary_format],
                output_filename=out_path.name,
                metadata=meta,
            )

        raise UnsupportedConversionError(
            f"Media operation '{op}' is planned for a future release and is not yet active."
        )
