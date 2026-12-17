"""Core Pillow/pillow-heif image processing operations with safety & EXIF orientation handling."""

from __future__ import annotations

import concurrent.futures
import json
import shutil
from pathlib import Path
from typing import Any, Callable

import pymupdf
from PIL import ExifTags, Image, ImageColor, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps, UnidentifiedImageError

from app.core.exceptions import (
    InvalidParametersError,
    MissingDependencyError,
    ProcessingError,
    ProcessingTimeoutError,
)
from app.engines.images.validation import HEIF_AVAILABLE, validate_image_output
from app.utils.naming import build_output_filename

_PILLOW_SAVE_FORMAT: dict[str, str] = {
    "jpg": "JPEG",
    "png": "PNG",
    "webp": "WEBP",
    "heic": "HEIF",
    "tiff": "TIFF",
    "gif": "GIF",
}

_RESAMPLING_FILTERS: dict[str, Image.Resampling] = {
    "lanczos": Image.Resampling.LANCZOS,
    "bicubic": Image.Resampling.BICUBIC,
    "bilinear": Image.Resampling.BILINEAR,
    "nearest": Image.Resampling.NEAREST,
}

# EXIF tag IDs that may carry large raw blobs or non-portable binary manufacturer dumps
_SKIPPED_EXIF_TAGS = frozenset({
    37500,  # MakerNote
    37510,  # UserComment (if raw undefined binary)
    50341,  # PrintImageMatching
})


def parse_rgb_background(color_value: str) -> tuple[int, int, int]:
    """Parse a hex or named CSS color string into an opaque RGB tuple."""
    raw = (color_value or "#FFFFFF").strip()
    try:
        rgba_or_rgb = ImageColor.getrgb(raw)
    except ValueError as exc:
        raise InvalidParametersError(
            f"Invalid background_color '{color_value}'. Use hex (e.g. '#FFFFFF') or named colors ('white', 'black')."
        ) from exc

    if len(rgba_or_rgb) == 4:
        r, g, b, a = rgba_or_rgb
        if a == 0:
            raise InvalidParametersError("JPEG background_color cannot be fully transparent.")
        return (r, g, b)
    if len(rgba_or_rgb) == 3:
        return rgba_or_rgb  # type: ignore[return-value]
    gray = rgba_or_rgb[0]
    return (gray, gray, gray)


def _flatten_transparency(img: Image.Image, bg_rgb: tuple[int, int, int]) -> Image.Image:
    """Composite transparent/paletted modes onto an opaque RGB background."""
    if img.mode == "P" and "transparency" in img.info:
        img = img.convert("RGBA")
    if img.mode in {"RGBA", "LA", "PA"}:
        rgba = img.convert("RGBA")
        background = Image.new("RGBA", rgba.size, bg_rgb + (255,))
        composited = Image.alpha_composite(background, rgba)
        return composited.convert("RGB")
    if img.mode != "RGB":
        return img.convert("RGB")
    return img


def _normalize_save_mode(img: Image.Image, target_fmt: str, bg_rgb: tuple[int, int, int]) -> Image.Image:
    """Ensure Pillow image mode is compatible with the target encoder while preserving alpha when supported."""
    if target_fmt == "jpg":
        return _flatten_transparency(img, bg_rgb)
    if target_fmt == "png":
        if img.mode == "P" and "transparency" in img.info:
            return img.convert("RGBA")
        if img.mode not in {"1", "L", "LA", "P", "RGB", "RGBA"}:
            return img.convert("RGBA" if "A" in img.mode else "RGB")
        return img
    if target_fmt == "webp":
        if img.mode == "P":
            return img.convert("RGBA" if "transparency" in img.info else "RGB")
        if img.mode not in {"RGB", "RGBA"}:
            return img.convert("RGBA" if "A" in img.mode or img.mode == "LA" else "RGB")
        return img
    if target_fmt == "heic":
        if img.mode == "P":
            return img.convert("RGBA" if "transparency" in img.info else "RGB")
        if img.mode not in {"RGB", "RGBA"}:
            return img.convert("RGBA" if "A" in img.mode else "RGB")
        return img
    if target_fmt == "tiff":
        if img.mode == "P":
            return img.convert("RGBA" if "transparency" in img.info else "RGB")
        if img.mode not in {"1", "L", "LA", "RGB", "RGBA"}:
            return img.convert("RGBA" if "A" in img.mode else "RGB")
        return img
    return img


def load_watermark_font(font_size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    """Load scalable Pillow default bitmap/TrueType font cleanly without OS-specific font paths."""
    try:
        return ImageFont.load_default(size=font_size)
    except TypeError:
        return ImageFont.load_default()


def render_text_watermark_layer(
    *,
    width: int,
    height: int,
    text: str,
    position: str = "bottom_right",
    opacity: float = 0.45,
    font_size: int = 32,
    rgb_color: tuple[int, int, int] = (255, 255, 255),
) -> Image.Image:
    """Render an RGBA transparent canvas with single or tiled text watermark overlay."""
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    font = load_watermark_font(font_size)
    alpha_val = max(10, min(255, round(opacity * 255)))
    fill_rgba = rgb_color + (alpha_val,)

    bbox = draw.textbbox((0, 0), text, font=font)
    txt_w = max(1, bbox[2] - bbox[0])
    txt_h = max(1, bbox[3] - bbox[1])
    pad = max(12, min(width, height) // 25)

    pos = position.lower().strip()
    if pos == "tile":
        step_x = txt_w + max(40, txt_w // 2)
        step_y = txt_h + max(40, txt_h * 2)
        for y in range(pad, height, step_y):
            for x in range(pad, width, step_x):
                draw.text((x, y), text, font=font, fill=fill_rgba)
        return overlay

    if pos == "top_left":
        x, y = pad, pad
    elif pos == "top_right":
        x, y = max(pad, width - txt_w - pad), pad
    elif pos == "bottom_left":
        x, y = pad, max(pad, height - txt_h - pad)
    elif pos == "center":
        x, y = max(0, (width - txt_w) // 2), max(0, (height - txt_h) // 2)
    else:  # bottom_right
        x, y = max(pad, width - txt_w - pad), max(pad, height - txt_h - pad)

    draw.text((x, y), text, font=font, fill=fill_rgba)
    return overlay


def _sanitize_exif_value(value: Any) -> Any:
    """Convert Pillow EXIF values to safe JSON primitives without binary blobs."""
    if isinstance(value, (int, float, bool)):
        return value
    if isinstance(value, str):
        return value.replace("\x00", "").strip()
    if isinstance(value, bytes):
        if len(value) <= 64:
            decoded = value.decode("utf-8", errors="ignore").replace("\x00", "").strip()
            return decoded or f"<{len(value)} bytes>"
        return f"<{len(value)} bytes>"
    if isinstance(value, (list, tuple)):
        return [_sanitize_exif_value(item) for item in value[:16]]
    # Handle Pillow IFDRational / Fraction-like objects
    if hasattr(value, "numerator") and hasattr(value, "denominator"):
        try:
            return round(float(value), 6)
        except Exception:
            return str(value)
    return str(value)


class ImageOperations:
    """Implements safe Pillow/pillow-heif image conversions, compression, resizing, editing, and utilities."""

    def __init__(
        self,
        *,
        max_pixels: int,
        max_dimension: int,
        timeout_seconds: int,
    ) -> None:
        self.max_pixels = max_pixels
        self.max_dimension = max_dimension
        self.timeout_seconds = timeout_seconds

    def _run_with_timeout(
        self,
        fn: Callable[[], tuple[Path, dict[str, Any]]],
        *,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        if cancel_check():
            raise ProcessingError("Job was cancelled prior to image execution.")

        with concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="img-op") as pool:
            future = pool.submit(fn)
            try:
                return future.result(timeout=self.timeout_seconds)
            except concurrent.futures.TimeoutError as exc:
                raise ProcessingTimeoutError(
                    f"Image processing exceeded the {self.timeout_seconds}-second timeout."
                ) from exc

    def _open_oriented_image(
        self,
        input_path: Path,
        *,
        source_format: str,
        preserve_exif: bool = True,
    ) -> tuple[Image.Image, dict[str, Any]]:
        if source_format == "heic" and not HEIF_AVAILABLE:
            raise MissingDependencyError(
                "pillow-heif is required to decode HEIC/HEIF images.",
                details={"missing_dependency": "pillow-heif"},
            )

        Image.MAX_IMAGE_PIXELS = self.max_pixels
        try:
            with input_path.open("rb") as handle:
                with Image.open(handle) as raw_img:
                    raw_img.load()
                    raw_w, raw_h = raw_img.size
                    if (
                        raw_w < 1
                        or raw_h < 1
                        or raw_w > self.max_dimension
                        or raw_h > self.max_dimension
                        or (raw_w * raw_h) > self.max_pixels
                    ):
                        raise InvalidParametersError(
                            f"Input image dimensions ({raw_w}x{raw_h}) exceed configured safety limits."
                        )

                    raw_exif = raw_img.getexif()
                    orig_orientation = raw_exif.get(ExifTags.Base.Orientation) if raw_exif else None
                    icc_profile = raw_img.info.get("icc_profile")
                    dpi = raw_img.info.get("dpi")
                    raw_mode = raw_img.mode
                    has_alpha = raw_mode in {"RGBA", "LA", "PA"} or ("transparency" in raw_img.info)

                    oriented = ImageOps.exif_transpose(raw_img)
                    # Materialize detached pixel buffer so underlying stream can close immediately
                    detached = oriented.copy()
        except (InvalidParametersError, MissingDependencyError):
            raise
        except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError, SyntaxError, EOFError) as exc:
            raise ProcessingError("Failed to decode input image file safely.") from exc

        exif_bytes = b""
        if preserve_exif:
            exif_obj = detached.getexif()
            if ExifTags.Base.Orientation in exif_obj:
                del exif_obj[ExifTags.Base.Orientation]
            if len(exif_obj) > 0:
                exif_bytes = exif_obj.tobytes()

        context = {
            "raw_width": raw_w,
            "raw_height": raw_h,
            "width": detached.width,
            "height": detached.height,
            "raw_mode": raw_mode,
            "has_alpha": bool(has_alpha),
            "exif_orientation_applied": int(orig_orientation) if orig_orientation is not None else None,
            "exif_bytes": exif_bytes,
            "icc_profile": icc_profile if isinstance(icc_profile, bytes) else None,
            "dpi": dpi,
        }
        return detached, context

    def _save_image_artifact(
        self,
        *,
        img: Image.Image,
        out_path: Path,
        target_fmt: str,
        bg_rgb: tuple[int, int, int] = (255, 255, 255),
        quality: int = 90,
        optimize: bool = True,
        lossless: bool = False,
        exif_bytes: bytes | None = None,
        icc_profile: bytes | None = None,
    ) -> dict[str, Any]:
        if target_fmt == "heic" and not HEIF_AVAILABLE:
            raise MissingDependencyError(
                "pillow-heif is required to encode HEIC/HEIF images.",
                details={"missing_dependency": "pillow-heif"},
            )

        prepared = _normalize_save_mode(img, target_fmt, bg_rgb)
        pil_fmt = _PILLOW_SAVE_FORMAT[target_fmt]
        save_kwargs: dict[str, Any] = {"format": pil_fmt}

        if target_fmt == "jpg":
            save_kwargs["quality"] = quality
            save_kwargs["optimize"] = optimize
        elif target_fmt == "png":
            save_kwargs["optimize"] = optimize
            save_kwargs["compress_level"] = 9 if optimize else 6
        elif target_fmt == "webp":
            save_kwargs["quality"] = quality
            save_kwargs["lossless"] = lossless
            save_kwargs["method"] = 6 if optimize else 4
        elif target_fmt == "heic":
            save_kwargs["quality"] = quality
        elif target_fmt == "tiff":
            save_kwargs["compression"] = "tiff_deflate"

        if exif_bytes:
            save_kwargs["exif"] = exif_bytes
        if icc_profile:
            save_kwargs["icc_profile"] = icc_profile

        try:
            with out_path.open("wb") as out_handle:
                prepared.save(out_handle, **save_kwargs)
        except Exception as exc:
            raise ProcessingError(f"Failed to encode output {target_fmt.upper()} image.") from exc

        return validate_image_output(
            out_path,
            target_fmt,
            max_pixels=self.max_pixels,
            max_dimension=self.max_dimension,
        )

    def convert_format(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        source_format: str,
        target_format: str,
        quality: int = 90,
        background_color: str = "#FFFFFF",
        lossless: bool = False,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        bg_rgb = parse_rgb_background(background_color)
        out_name = build_output_filename(original_name, target_format)
        out_path = workdir / out_name
        original_size = input_path.stat().st_size

        def _work() -> tuple[Path, dict[str, Any]]:
            img, ctx = self._open_oriented_image(input_path, source_format=source_format, preserve_exif=True)
            try:
                val_meta = self._save_image_artifact(
                    img=img,
                    out_path=out_path,
                    target_fmt=target_format,
                    bg_rgb=bg_rgb,
                    quality=quality,
                    optimize=True,
                    lossless=lossless,
                    exif_bytes=ctx["exif_bytes"],
                    icc_profile=ctx["icc_profile"],
                )
            finally:
                img.close()

            val_meta.update({
                "source_format": source_format,
                "target_format": target_format,
                "original_size_bytes": original_size,
                "transparency_flattened": bool(target_format == "jpg" and ctx["has_alpha"]),
                "exif_orientation_applied": ctx["exif_orientation_applied"],
            })
            if target_format == "jpg" and ctx["has_alpha"]:
                val_meta["background_color"] = background_color
            return out_path, val_meta

        return self._run_with_timeout(_work, cancel_check=cancel_check)

    def compress_image(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        source_format: str,
        quality: int = 80,
        optimize: bool = True,
        lossless: bool = False,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        if source_format not in {"jpg", "png", "webp"}:
            raise InvalidParametersError(f"Compression is supported for JPG, PNG, and WebP (got '{source_format}').")

        out_name = build_output_filename(original_name, source_format, suffix="_compressed")
        out_path = workdir / out_name
        original_size = input_path.stat().st_size

        def _work() -> tuple[Path, dict[str, Any]]:
            img, ctx = self._open_oriented_image(input_path, source_format=source_format, preserve_exif=True)
            try:
                attempt_path = workdir / f"_compress_attempt.{source_format}"
                val_meta = self._save_image_artifact(
                    img=img,
                    out_path=attempt_path,
                    target_fmt=source_format,
                    quality=quality,
                    optimize=optimize,
                    lossless=lossless,
                    exif_bytes=ctx["exif_bytes"],
                    icc_profile=ctx["icc_profile"],
                )
            finally:
                img.close()

            attempted_size = attempt_path.stat().st_size
            preserved_original = False

            if attempted_size >= original_size:
                # Re-encoding did not save bytes; preserve the original file to avoid unnecessary bloat or quality loss
                shutil.copyfile(input_path, out_path)
                attempt_path.unlink(missing_ok=True)
                preserved_original = True
                val_meta = validate_image_output(
                    out_path,
                    source_format,
                    max_pixels=self.max_pixels,
                    max_dimension=self.max_dimension,
                )
            else:
                attempt_path.replace(out_path)

            final_size = out_path.stat().st_size
            reduction_bytes = original_size - final_size
            reduction_percent = round((reduction_bytes / original_size) * 100.0, 2) if original_size > 0 else 0.0

            val_meta.update({
                "original_size_bytes": original_size,
                "attempted_compressed_size_bytes": attempted_size,
                "output_size_bytes": final_size,
                "size_reduction_bytes": reduction_bytes,
                "reduction_percent": reduction_percent,
                "quality": quality if source_format in {"jpg", "webp"} else None,
                "optimize": optimize,
                "lossless": lossless if source_format == "webp" else (source_format == "png"),
                "preserved_original": preserved_original,
            })
            if preserved_original:
                val_meta["note"] = (
                    "Re-encoding produced a larger or equal file size; original image bytes were preserved "
                    "to prevent bloat and unnecessary quality degradation."
                )
            return out_path, val_meta

        return self._run_with_timeout(_work, cancel_check=cancel_check)

    def compute_resize_dimensions(
        self,
        *,
        orig_w: int,
        orig_h: int,
        width: int | None,
        height: int | None,
        scale_percent: float | None,
        maintain_aspect_ratio: bool,
    ) -> tuple[int, int]:
        """Compute and validate target resize dimensions cleanly."""
        if scale_percent is not None:
            if width is not None or height is not None:
                raise InvalidParametersError("Provide either 'scale_percent' or 'width'/'height', not both.")
            if scale_percent <= 0 or scale_percent > 1000:
                raise InvalidParametersError("Parameter 'scale_percent' must be between 1 and 1000.")
            target_w = round(orig_w * (scale_percent / 100.0))
            target_h = round(orig_h * (scale_percent / 100.0))
        else:
            if width is None and height is None:
                raise InvalidParametersError("Specify 'scale_percent', 'width', or 'height' to resize an image.")
            if width is not None and width < 1:
                raise InvalidParametersError("Parameter 'width' must be >= 1.")
            if height is not None and height < 1:
                raise InvalidParametersError("Parameter 'height' must be >= 1.")

            if not maintain_aspect_ratio:
                if width is None or height is None:
                    raise InvalidParametersError(
                        "Both 'width' and 'height' are required when 'maintain_aspect_ratio' is false."
                    )
                target_w, target_h = width, height
            else:
                if width is not None and height is not None:
                    ratio = min(width / orig_w, height / orig_h)
                    target_w = round(orig_w * ratio)
                    target_h = round(orig_h * ratio)
                elif width is not None:
                    target_w = width
                    target_h = round(orig_h * (width / orig_w))
                else:
                    assert height is not None
                    target_h = height
                    target_w = round(orig_w * (height / orig_h))

        if target_w < 1 or target_h < 1:
            raise InvalidParametersError(
                "Computed output dimensions resulted in a zero-pixel side; increase scale or target dimensions."
            )
        if target_w > self.max_dimension or target_h > self.max_dimension:
            raise InvalidParametersError(
                f"Target dimensions ({target_w}x{target_h}) exceed maximum side limit of {self.max_dimension}px."
            )
        if (target_w * target_h) > self.max_pixels:
            raise InvalidParametersError(
                f"Target pixel count ({target_w * target_h}) exceeds maximum limit of {self.max_pixels} pixels."
            )
        return target_w, target_h

    def resize_image(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        source_format: str,
        width: int | None = None,
        height: int | None = None,
        scale_percent: float | None = None,
        maintain_aspect_ratio: bool = True,
        resampling: str = "lanczos",
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        resample_filter = _RESAMPLING_FILTERS.get(resampling.lower().strip())
        if resample_filter is None:
            raise InvalidParametersError(
                "Parameter 'resampling' must be one of 'lanczos', 'bicubic', 'bilinear', or 'nearest'."
            )

        out_name = build_output_filename(original_name, source_format, suffix="_resized")
        out_path = workdir / out_name

        def _work() -> tuple[Path, dict[str, Any]]:
            img, ctx = self._open_oriented_image(input_path, source_format=source_format, preserve_exif=True)
            try:
                target_w, target_h = self.compute_resize_dimensions(
                    orig_w=img.width,
                    orig_h=img.height,
                    width=width,
                    height=height,
                    scale_percent=scale_percent,
                    maintain_aspect_ratio=maintain_aspect_ratio,
                )
                resized = img.resize((target_w, target_h), resample=resample_filter)
                try:
                    val_meta = self._save_image_artifact(
                        img=resized,
                        out_path=out_path,
                        target_fmt=source_format,
                        quality=92,
                        optimize=True,
                        exif_bytes=ctx["exif_bytes"],
                        icc_profile=ctx["icc_profile"],
                    )
                finally:
                    resized.close()
            finally:
                img.close()

            val_meta.update({
                "original_width": ctx["width"],
                "original_height": ctx["height"],
                "maintain_aspect_ratio": maintain_aspect_ratio,
                "resampling": resampling,
            })
            return out_path, val_meta

        return self._run_with_timeout(_work, cancel_check=cancel_check)

    def crop_image(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        source_format: str,
        left: int,
        top: int,
        right: int,
        bottom: int,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        out_name = build_output_filename(original_name, source_format, suffix="_cropped")
        out_path = workdir / out_name

        def _work() -> tuple[Path, dict[str, Any]]:
            img, ctx = self._open_oriented_image(input_path, source_format=source_format, preserve_exif=True)
            try:
                if left < 0 or top < 0 or right <= left or bottom <= top:
                    raise InvalidParametersError(
                        "Invalid crop coordinates: require 0 <= left < right and 0 <= top < bottom."
                    )
                if right > img.width or bottom > img.height:
                    raise InvalidParametersError(
                        f"Crop box ({left}, {top}, {right}, {bottom}) exceeds image bounds ({img.width}x{img.height}).",
                        details={"image_width": img.width, "image_height": img.height},
                    )
                cropped = img.crop((left, top, right, bottom))
                try:
                    val_meta = self._save_image_artifact(
                        img=cropped,
                        out_path=out_path,
                        target_fmt=source_format,
                        quality=92,
                        optimize=True,
                        exif_bytes=ctx["exif_bytes"],
                        icc_profile=ctx["icc_profile"],
                    )
                finally:
                    cropped.close()
            finally:
                img.close()

            val_meta.update({
                "original_width": ctx["width"],
                "original_height": ctx["height"],
                "crop_box": {"left": left, "top": top, "right": right, "bottom": bottom},
            })
            return out_path, val_meta

        return self._run_with_timeout(_work, cancel_check=cancel_check)

    def rotate_image(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        source_format: str,
        angle: int,
        background_color: str = "#FFFFFF",
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        if angle == 0 or angle < -359 or angle > 359:
            raise InvalidParametersError("Parameter 'angle' must be a non-zero integer between -359 and 359.")
        bg_rgb = parse_rgb_background(background_color)
        out_name = build_output_filename(original_name, source_format, suffix=f"_rot{angle}")
        out_path = workdir / out_name

        def _work() -> tuple[Path, dict[str, Any]]:
            img, ctx = self._open_oriented_image(input_path, source_format=source_format, preserve_exif=True)
            try:
                normalized_cw = angle % 360
                if normalized_cw == 90:
                    rotated = img.transpose(Image.Transpose.ROTATE_270)
                elif normalized_cw == 180:
                    rotated = img.transpose(Image.Transpose.ROTATE_180)
                elif normalized_cw == 270:
                    rotated = img.transpose(Image.Transpose.ROTATE_90)
                else:
                    # Pillow rotate() rotates counter-clockwise; negate for intuitive clockwise angle
                    fill: Any = bg_rgb + (0,) if "A" in img.mode else bg_rgb
                    work_img = img.convert("RGBA") if (source_format in {"png", "webp", "heic"} and img.mode == "P") else img
                    rotated = work_img.rotate(
                        -angle,
                        resample=Image.Resampling.BICUBIC,
                        expand=True,
                        fillcolor=fill,
                    )

                try:
                    if (
                        rotated.width > self.max_dimension
                        or rotated.height > self.max_dimension
                        or (rotated.width * rotated.height) > self.max_pixels
                    ):
                        raise InvalidParametersError("Rotated image dimensions exceed maximum configured limits.")

                    val_meta = self._save_image_artifact(
                        img=rotated,
                        out_path=out_path,
                        target_fmt=source_format,
                        bg_rgb=bg_rgb,
                        quality=92,
                        optimize=True,
                        exif_bytes=ctx["exif_bytes"],
                        icc_profile=ctx["icc_profile"],
                    )
                finally:
                    rotated.close()
            finally:
                img.close()

            val_meta.update({
                "angle_clockwise": angle,
                "original_width": ctx["width"],
                "original_height": ctx["height"],
            })
            return out_path, val_meta

        return self._run_with_timeout(_work, cancel_check=cancel_check)

    def flip_image(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        source_format: str,
        direction: str = "horizontal",
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        clean_dir = direction.lower().strip()
        if clean_dir == "horizontal":
            op = Image.Transpose.FLIP_LEFT_RIGHT
        elif clean_dir == "vertical":
            op = Image.Transpose.FLIP_TOP_BOTTOM
        else:
            raise InvalidParametersError("Parameter 'direction' must be 'horizontal' or 'vertical'.")

        out_name = build_output_filename(original_name, source_format, suffix=f"_flip_{clean_dir}")
        out_path = workdir / out_name

        def _work() -> tuple[Path, dict[str, Any]]:
            img, ctx = self._open_oriented_image(input_path, source_format=source_format, preserve_exif=True)
            try:
                flipped = img.transpose(op)
                try:
                    val_meta = self._save_image_artifact(
                        img=flipped,
                        out_path=out_path,
                        target_fmt=source_format,
                        quality=92,
                        optimize=True,
                        exif_bytes=ctx["exif_bytes"],
                        icc_profile=ctx["icc_profile"],
                    )
                finally:
                    flipped.close()
            finally:
                img.close()

            val_meta["direction"] = clean_dir
            return out_path, val_meta

        return self._run_with_timeout(_work, cancel_check=cancel_check)

    def extract_metadata(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        source_format: str,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        if source_format == "heic" and not HEIF_AVAILABLE:
            raise MissingDependencyError("pillow-heif is required to inspect HEIC/HEIF metadata.")

        out_name = build_output_filename(original_name, "json", suffix="_metadata")
        out_path = workdir / out_name
        file_size = input_path.stat().st_size

        def _work() -> tuple[Path, dict[str, Any]]:
            Image.MAX_IMAGE_PIXELS = self.max_pixels
            try:
                with input_path.open("rb") as handle:
                    with Image.open(handle) as img:
                        img.load()
                        width, height = img.size
                        raw_exif = img.getexif()
                        orientation = raw_exif.get(ExifTags.Base.Orientation) if raw_exif else None
                        disp_w, disp_h = (height, width) if orientation in {5, 6, 7, 8} else (width, height)

                        exif_map: dict[str, Any] = {}
                        if raw_exif:
                            for tag_id, val in raw_exif.items():
                                if tag_id in _SKIPPED_EXIF_TAGS:
                                    continue
                                tag_name = str(ExifTags.TAGS.get(tag_id, f"Tag_{tag_id}"))
                                exif_map[tag_name] = _sanitize_exif_value(val)

                            # Include safe IFD sub-blocks (e.g., ExifOffset 34665) without raw binary dumps
                            for sub_ifd_id in (0x8769,):  # Exif IFD
                                try:
                                    sub_ifd = raw_exif.get_ifd(sub_ifd_id)
                                    for sub_id, sub_val in sub_ifd.items():
                                        if sub_id in _SKIPPED_EXIF_TAGS:
                                            continue
                                        sub_name = str(ExifTags.TAGS.get(sub_id, f"Tag_{sub_id}"))
                                        if sub_name not in exif_map:
                                            exif_map[sub_name] = _sanitize_exif_value(sub_val)
                                except Exception:
                                    continue

                        dpi_info = img.info.get("dpi")
                        report: dict[str, Any] = {
                            "filename": original_name,
                            "format": img.format or source_format.upper(),
                            "width": width,
                            "height": height,
                            "display_width": disp_w,
                            "display_height": disp_h,
                            "color_mode": img.mode,
                            "file_size_bytes": file_size,
                            "has_alpha": bool(img.mode in {"RGBA", "LA", "PA"} or ("transparency" in img.info)),
                            "dpi": [round(float(x), 2) for x in dpi_info] if isinstance(dpi_info, tuple) else None,
                            "is_animated": bool(getattr(img, "is_animated", False)),
                            "frame_count": int(getattr(img, "n_frames", 1)),
                            "has_icc_profile": bool(img.info.get("icc_profile")),
                            "exif_orientation": int(orientation) if orientation is not None else None,
                            "has_exif": bool(exif_map),
                            "exif": exif_map,
                        }
            except Exception as exc:
                raise ProcessingError("Failed to inspect image metadata.") from exc

            out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
            validate_image_output(out_path, "json", max_pixels=self.max_pixels, max_dimension=self.max_dimension)
            return out_path, report

        return self._run_with_timeout(_work, cancel_check=cancel_check)

    def strip_exif(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        source_format: str,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        out_name = build_output_filename(original_name, source_format, suffix="_clean")
        out_path = workdir / out_name

        def _work() -> tuple[Path, dict[str, Any]]:
            # First bake EXIF orientation cleanly into pixels, then rebuild clean image without metadata chunks
            img, ctx = self._open_oriented_image(input_path, source_format=source_format, preserve_exif=False)
            try:
                with input_path.open("rb") as h_cnt:
                    with Image.open(h_cnt) as probe:
                        raw_exif = probe.getexif()
                        before_count = len(raw_exif) if raw_exif else 0

                clean_img = img.copy()
                clean_img.info.clear()

                try:
                    val_meta = self._save_image_artifact(
                        img=clean_img,
                        out_path=out_path,
                        target_fmt=source_format,
                        quality=95,
                        optimize=True,
                        exif_bytes=None,
                        icc_profile=None,
                    )
                finally:
                    clean_img.close()
            finally:
                img.close()

            with out_path.open("rb") as h_after:
                with Image.open(h_after) as check:
                    after_exif = check.getexif()
                    after_count = len(after_exif) if after_exif else 0

            val_meta.update({
                "exif_removed": True,
                "had_exif": before_count > 0,
                "exif_tag_count_before": before_count,
                "exif_tag_count_after": after_count,
                "exif_orientation_baked": ctx["exif_orientation_applied"],
            })
            return out_path, val_meta

        return self._run_with_timeout(_work, cancel_check=cancel_check)

    def image_to_pdf(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        source_format: str,
        page_size: str = "fit",
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        chosen_size = page_size.lower().strip()
        if chosen_size not in {"fit", "a4", "letter"}:
            raise InvalidParametersError("Parameter 'page_size' must be 'fit', 'a4', or 'letter'.")

        out_name = build_output_filename(original_name, "pdf")
        out_path = workdir / out_name

        def _work() -> tuple[Path, dict[str, Any]]:
            img, ctx = self._open_oriented_image(input_path, source_format=source_format, preserve_exif=False)
            try:
                rgb_img = _flatten_transparency(img, (255, 255, 255))
                staged_img_path = workdir / "_pdf_embed.png"
                try:
                    rgb_img.save(staged_img_path, format="PNG")
                    img_w, img_h = rgb_img.size
                finally:
                    if rgb_img is not img:
                        rgb_img.close()
            finally:
                img.close()

            dpi_raw = ctx.get("dpi")
            dpi_x = float(dpi_raw[0]) if isinstance(dpi_raw, tuple) and len(dpi_raw) >= 1 and dpi_raw[0] >= 1 else 72.0
            dpi_y = float(dpi_raw[1]) if isinstance(dpi_raw, tuple) and len(dpi_raw) >= 2 and dpi_raw[1] >= 1 else 72.0
            pt_w = max(1.0, img_w * (72.0 / dpi_x))
            pt_h = max(1.0, img_h * (72.0 / dpi_y))

            doc = pymupdf.open()
            try:
                if chosen_size == "fit":
                    page = doc.new_page(width=pt_w, height=pt_h)
                    target_rect = pymupdf.Rect(0, 0, pt_w, pt_h)
                else:
                    paper = pymupdf.paper_rect(chosen_size)
                    page = doc.new_page(width=paper.width, height=paper.height)
                    margin = 36.0
                    avail_w = paper.width - 2 * margin
                    avail_h = paper.height - 2 * margin
                    scale = min(avail_w / pt_w, avail_h / pt_h)
                    draw_w = pt_w * scale
                    draw_h = pt_h * scale
                    x0 = (paper.width - draw_w) / 2.0
                    y0 = (paper.height - draw_h) / 2.0
                    target_rect = pymupdf.Rect(x0, y0, x0 + draw_w, y0 + draw_h)

                page.insert_image(target_rect, filename=str(staged_img_path))
                doc.save(str(out_path), deflate=True)
            finally:
                doc.close()
                staged_img_path.unlink(missing_ok=True)

            val_meta = validate_image_output(
                out_path,
                "pdf",
                max_pixels=self.max_pixels,
                max_dimension=self.max_dimension,
            )
            val_meta.update({
                "source_width": img_w,
                "source_height": img_h,
                "page_size": chosen_size,
                "exif_orientation_applied": ctx["exif_orientation_applied"],
            })
            return out_path, val_meta

        return self._run_with_timeout(_work, cancel_check=cancel_check)

    def watermark_image(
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

        out_name = build_output_filename(original_name, source_format, suffix="_watermarked")
        out_path = workdir / out_name

        def _work() -> tuple[Path, dict[str, Any]]:
            img, ctx = self._open_oriented_image(input_path, source_format=source_format, preserve_exif=True)
            try:
                base_rgba = img.convert("RGBA")
                layer = render_text_watermark_layer(
                    width=base_rgba.width,
                    height=base_rgba.height,
                    text=clean_text,
                    position=pos,
                    opacity=opacity,
                    font_size=font_size,
                    rgb_color=rgb_color,
                )
                composited = Image.alpha_composite(base_rgba, layer)
                if not ctx["has_alpha"] and img.mode in {"RGB", "L", "P"}:
                    final_img = composited.convert("RGB" if img.mode != "L" else "L")
                else:
                    final_img = composited
                try:
                    val_meta = self._save_image_artifact(
                        img=final_img,
                        out_path=out_path,
                        target_fmt=source_format,
                        quality=92,
                        optimize=True,
                        exif_bytes=ctx["exif_bytes"],
                        icc_profile=ctx["icc_profile"],
                    )
                finally:
                    base_rgba.close()
                    layer.close()
                    composited.close()
                    if final_img is not composited:
                        final_img.close()
            finally:
                img.close()

            val_meta.update({
                "watermark_position": pos,
                "opacity": opacity,
                "font_size": font_size,
            })
            return out_path, val_meta

        return self._run_with_timeout(_work, cancel_check=cancel_check)

    def filter_image(
        self,
        *,
        input_path: Path,
        workdir: Path,
        original_name: str,
        source_format: str,
        preset: str = "none",
        brightness: float = 1.0,
        contrast: float = 1.0,
        saturation: float = 1.0,
        sharpness: float = 1.0,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        chosen_preset = preset.lower().strip()
        if chosen_preset not in {"none", "grayscale", "sepia", "blur", "sharpen", "invert"}:
            raise InvalidParametersError(
                "Parameter 'preset' must be 'none', 'grayscale', 'sepia', 'blur', 'sharpen', or 'invert'."
            )

        out_name = build_output_filename(original_name, source_format, suffix="_filtered")
        out_path = workdir / out_name

        def _work() -> tuple[Path, dict[str, Any]]:
            img, ctx = self._open_oriented_image(input_path, source_format=source_format, preserve_exif=True)
            alpha_band = None
            try:
                if ctx["has_alpha"] or "A" in img.mode:
                    rgba = img.convert("RGBA")
                    r, g, b, alpha_band = rgba.split()
                    rgb_work = Image.merge("RGB", (r, g, b))
                    rgba.close()
                else:
                    rgb_work = img.convert("RGB")

                if chosen_preset == "grayscale":
                    rgb_work = ImageOps.grayscale(rgb_work).convert("RGB")
                elif chosen_preset == "sepia":
                    gray = ImageOps.grayscale(rgb_work)
                    rgb_work = ImageOps.colorize(gray, black="#241509", white="#F6E5C6")
                    gray.close()
                elif chosen_preset == "blur":
                    rgb_work = rgb_work.filter(ImageFilter.GaussianBlur(radius=2.0))
                elif chosen_preset == "sharpen":
                    rgb_work = rgb_work.filter(ImageFilter.SHARPEN)
                elif chosen_preset == "invert":
                    rgb_work = ImageOps.invert(rgb_work)

                if abs(brightness - 1.0) > 1e-3:
                    rgb_work = ImageEnhance.Brightness(rgb_work).enhance(brightness)
                if abs(contrast - 1.0) > 1e-3:
                    rgb_work = ImageEnhance.Contrast(rgb_work).enhance(contrast)
                if abs(saturation - 1.0) > 1e-3:
                    rgb_work = ImageEnhance.Color(rgb_work).enhance(saturation)
                if abs(sharpness - 1.0) > 1e-3:
                    rgb_work = ImageEnhance.Sharpness(rgb_work).enhance(sharpness)

                if alpha_band is not None:
                    final_img = Image.merge("RGBA", (*rgb_work.split(), alpha_band))
                else:
                    final_img = rgb_work

                val_meta = self._save_image_artifact(
                    img=final_img,
                    out_path=out_path,
                    target_fmt=source_format,
                    quality=92,
                    optimize=True,
                    exif_bytes=ctx["exif_bytes"],
                    icc_profile=ctx["icc_profile"],
                )
            finally:
                img.close()

            val_meta.update({
                "preset": chosen_preset,
                "brightness": brightness,
                "contrast": contrast,
                "saturation": saturation,
                "sharpness": sharpness,
            })
            return out_path, val_meta

        return self._run_with_timeout(_work, cancel_check=cancel_check)

    def images_to_gif(
        self,
        *,
        input_items: list[tuple[Path, str]],
        workdir: Path,
        original_name: str,
        frame_duration_ms: int = 500,
        loop_count: int = 0,
        max_width: int = 640,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, Any]]:
        if len(input_items) < 2:
            raise InvalidParametersError("Creating an animated GIF requires at least 2 images.")
        if frame_duration_ms < 50 or frame_duration_ms > 5000:
            raise InvalidParametersError("Parameter 'frame_duration_ms' must be between 50 and 5000.")
        if loop_count < 0 or loop_count > 100:
            raise InvalidParametersError("Parameter 'loop_count' must be between 0 and 100.")
        if max_width < 64 or max_width > 1920:
            raise InvalidParametersError("Parameter 'max_width' must be between 64 and 1920.")

        out_name = build_output_filename(original_name, "gif", suffix="_animated")
        out_path = workdir / out_name

        def _work() -> tuple[Path, dict[str, Any]]:
            frames_rgba: list[Image.Image] = []
            try:
                target_size: tuple[int, int] | None = None
                for src_path, src_fmt in input_items:
                    if cancel_check():
                        raise ProcessingError("Job cancelled while preparing GIF frames.")
                    img, _ = self._open_oriented_image(src_path, source_format=src_fmt, preserve_exif=False)
                    try:
                        rgb_frame = _flatten_transparency(img, (255, 255, 255))
                        if target_size is None:
                            if rgb_frame.width > max_width:
                                scale = max_width / rgb_frame.width
                                target_size = (max_width, max(1, round(rgb_frame.height * scale)))
                            else:
                                target_size = (rgb_frame.width, rgb_frame.height)
                        if rgb_frame.size != target_size:
                            fitted = ImageOps.pad(
                                rgb_frame,
                                target_size,
                                method=Image.Resampling.LANCZOS,
                                color=(255, 255, 255),
                            )
                        else:
                            fitted = rgb_frame.copy()
                        frames_rgba.append(fitted.convert("P", palette=Image.Palette.ADAPTIVE))
                    finally:
                        img.close()

                frames_rgba[0].save(
                    str(out_path),
                    format="GIF",
                    save_all=True,
                    append_images=frames_rgba[1:],
                    duration=frame_duration_ms,
                    loop=loop_count,
                    optimize=True,
                )
            finally:
                for fr in frames_rgba:
                    fr.close()

            val_meta = validate_image_output(
                out_path,
                "gif",
                max_pixels=self.max_pixels,
                max_dimension=self.max_dimension,
            )
            val_meta.update({
                "frame_count": len(input_items),
                "frame_duration_ms": frame_duration_ms,
                "loop_count": loop_count,
            })
            return out_path, val_meta

        return self._run_with_timeout(_work, cancel_check=cancel_check)
