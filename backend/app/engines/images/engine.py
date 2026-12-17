"""Image Processing Engine coordinating format conversion, compression, resizing, editing, and utilities."""

from __future__ import annotations

from typing import Any

from app.config import Settings
from app.core.constants import (
    FileCategory,
    MIME_GIF,
    MIME_HEIC,
    MIME_JPEG,
    MIME_PDF,
    MIME_PNG,
    MIME_TIFF,
    MIME_WEBP,
    PremiumTier,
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
from app.engines.images.operations import ImageOperations, parse_rgb_background
from app.engines.images.validation import HEIF_AVAILABLE

try:
    import pymupdf as _pymupdf  # noqa: F401
    PYMUPDF_AVAILABLE = True
except ImportError:
    PYMUPDF_AVAILABLE = False

_OUTPUT_MIME_BY_FORMAT: dict[str, str] = {
    "jpg": MIME_JPEG,
    "png": MIME_PNG,
    "webp": MIME_WEBP,
    "heic": MIME_HEIC,
    "tiff": MIME_TIFF,
    "gif": MIME_GIF,
    "pdf": MIME_PDF,
    "json": "application/json",
}


class ImageProcessingEngine(BaseProcessingEngine):
    """Modular image processing engine built on Pillow and pillow-heif."""

    name = "image"
    category = FileCategory.IMAGE

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._ops = ImageOperations(
            max_pixels=settings.max_image_pixels,
            max_dimension=settings.max_image_dimension,
            timeout_seconds=settings.processing_timeout_seconds,
        )

        self._specs: list[OperationSpec] = [
            # A. Image Conversion
            OperationSpec(
                operation="png_to_jpg",
                label="Convert PNG to JPG",
                description="Convert a PNG image to JPEG, compositing transparent pixels onto a configurable background color.",
                engine=self.name,
                category=FileCategory.IMAGE,
                input_formats=("png",),
                output_format="jpg",
                required_dependencies=("pillow",),
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(
                        name="quality",
                        type="integer",
                        required=False,
                        default=90,
                        description="JPEG encoding quality (1 to 100).",
                    ),
                    ParameterDefinition(
                        name="background_color",
                        type="string",
                        required=False,
                        default="#FFFFFF",
                        description="Background color for transparent areas (e.g. '#FFFFFF', 'black').",
                    ),
                ),
            ),
            OperationSpec(
                operation="jpg_to_png",
                label="Convert JPG to PNG",
                description="Convert a JPEG image to lossless PNG while preserving dimensions and EXIF orientation.",
                engine=self.name,
                category=FileCategory.IMAGE,
                input_formats=("jpg",),
                output_format="png",
                required_dependencies=("pillow",),
                resource_tier="standard",
            ),
            OperationSpec(
                operation="webp_to_png",
                label="Convert WebP to PNG",
                description="Convert a WebP image to PNG while preserving transparency and dimensions.",
                engine=self.name,
                category=FileCategory.IMAGE,
                input_formats=("webp",),
                output_format="png",
                required_dependencies=("pillow",),
                resource_tier="standard",
            ),
            OperationSpec(
                operation="png_to_webp",
                label="Convert PNG to WebP",
                description="Convert a PNG image to WebP with alpha transparency preservation.",
                engine=self.name,
                category=FileCategory.IMAGE,
                input_formats=("png",),
                output_format="webp",
                required_dependencies=("pillow",),
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(
                        name="quality",
                        type="integer",
                        required=False,
                        default=85,
                        description="WebP encoding quality (1 to 100).",
                    ),
                    ParameterDefinition(
                        name="lossless",
                        type="boolean",
                        required=False,
                        default=False,
                        description="Use lossless WebP compression.",
                    ),
                ),
            ),
            OperationSpec(
                operation="jpg_to_webp",
                label="Convert JPG to WebP",
                description="Convert a JPEG image to WebP while preserving dimensions and EXIF orientation.",
                engine=self.name,
                category=FileCategory.IMAGE,
                input_formats=("jpg",),
                output_format="webp",
                required_dependencies=("pillow",),
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(
                        name="quality",
                        type="integer",
                        required=False,
                        default=85,
                        description="WebP encoding quality (1 to 100).",
                    ),
                ),
            ),
            OperationSpec(
                operation="heic_to_jpg",
                label="Convert HEIC to JPG",
                description="Convert an Apple HEIC/HEIF image to JPEG with EXIF orientation normalization.",
                engine=self.name,
                category=FileCategory.IMAGE,
                input_formats=("heic",),
                output_format="jpg",
                required_dependencies=("pillow", "pillow-heif"),
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(
                        name="quality",
                        type="integer",
                        required=False,
                        default=90,
                        description="JPEG encoding quality (1 to 100).",
                    ),
                    ParameterDefinition(
                        name="background_color",
                        type="string",
                        required=False,
                        default="#FFFFFF",
                        description="Background color if source HEIC includes alpha transparency.",
                    ),
                ),
            ),
            OperationSpec(
                operation="heic_to_png",
                label="Convert HEIC to PNG",
                description="Convert an Apple HEIC/HEIF image to lossless PNG preserving transparency and EXIF orientation.",
                engine=self.name,
                category=FileCategory.IMAGE,
                input_formats=("heic",),
                output_format="png",
                required_dependencies=("pillow", "pillow-heif"),
                resource_tier="standard",
            ),
            OperationSpec(
                operation="webp_to_jpg",
                label="Convert WebP to JPG",
                description="Convert a WebP image to JPEG, compositing transparency onto a configurable background color.",
                engine=self.name,
                category=FileCategory.IMAGE,
                input_formats=("webp",),
                output_format="jpg",
                required_dependencies=("pillow",),
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(
                        name="quality",
                        type="integer",
                        required=False,
                        default=90,
                        description="JPEG encoding quality (1 to 100).",
                    ),
                    ParameterDefinition(
                        name="background_color",
                        type="string",
                        required=False,
                        default="#FFFFFF",
                        description="Background color for transparent areas (e.g. '#FFFFFF', 'black').",
                    ),
                ),
            ),
            OperationSpec(
                operation="tiff_to_png",
                label="Convert TIFF to PNG",
                description="Convert a TIFF image to lossless PNG while preserving transparency and dimensions.",
                engine=self.name,
                category=FileCategory.IMAGE,
                input_formats=("tiff",),
                output_format="png",
                required_dependencies=("pillow",),
                resource_tier="standard",
            ),
            OperationSpec(
                operation="tiff_to_jpg",
                label="Convert TIFF to JPG",
                description="Convert a TIFF image to JPEG with configurable quality and background color.",
                engine=self.name,
                category=FileCategory.IMAGE,
                input_formats=("tiff",),
                output_format="jpg",
                required_dependencies=("pillow",),
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(
                        name="quality",
                        type="integer",
                        required=False,
                        default=90,
                        description="JPEG encoding quality (1 to 100).",
                    ),
                    ParameterDefinition(
                        name="background_color",
                        type="string",
                        required=False,
                        default="#FFFFFF",
                        description="Background color for transparent TIFF pixels.",
                    ),
                ),
            ),
            # B. Image Compression
            OperationSpec(
                operation="image_compress",
                label="Compress & Optimize Image",
                description="Optimize PNG or compress JPEG/WebP images; preserves original bytes if re-encoding would increase size.",
                engine=self.name,
                category=FileCategory.IMAGE,
                input_formats=("jpg", "png", "webp"),
                output_format="same_as_input",
                required_dependencies=("pillow",),
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(
                        name="quality",
                        type="integer",
                        required=False,
                        default=80,
                        description="Target quality (1 to 100) for JPEG and WebP.",
                    ),
                    ParameterDefinition(
                        name="optimize",
                        type="boolean",
                        required=False,
                        default=True,
                        description="Enable encoder entropy/zlib optimization.",
                    ),
                    ParameterDefinition(
                        name="lossless",
                        type="boolean",
                        required=False,
                        default=False,
                        description="Enable lossless mode for WebP compression.",
                    ),
                ),
                caveats=(
                    "JPEG and lossy WebP compression trade quality for size; PNG uses lossless zlib optimization. "
                    "If re-encoding cannot reduce size, original bytes are preserved."
                ),
            ),
            # C. Image Resizing
            OperationSpec(
                operation="image_resize",
                label="Resize Image",
                description="Resize by target width/height or percentage with aspect-ratio lock and selectable resampling.",
                engine=self.name,
                category=FileCategory.IMAGE,
                input_formats=("jpg", "png", "webp", "heic", "tiff"),
                output_format="same_as_input",
                required_dependencies=("pillow",),
                conditional_dependencies={"heic": ("pillow-heif",)},
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(
                        name="width",
                        type="integer",
                        required=False,
                        default=None,
                        description="Target width in pixels (1 to max_image_dimension).",
                    ),
                    ParameterDefinition(
                        name="height",
                        type="integer",
                        required=False,
                        default=None,
                        description="Target height in pixels (1 to max_image_dimension).",
                    ),
                    ParameterDefinition(
                        name="scale_percent",
                        type="number",
                        required=False,
                        default=None,
                        description="Percentage scale factor (1 to 1000). Mutually exclusive with width/height.",
                    ),
                    ParameterDefinition(
                        name="maintain_aspect_ratio",
                        type="boolean",
                        required=False,
                        default=True,
                        description="Lock aspect ratio when resizing by width/height.",
                    ),
                    ParameterDefinition(
                        name="resampling",
                        type="string",
                        required=False,
                        default="lanczos",
                        description="Resampling filter ('lanczos', 'bicubic', 'bilinear', or 'nearest').",
                        options=("lanczos", "bicubic", "bilinear", "nearest"),
                    ),
                ),
            ),
            # D. Basic Image Editing
            OperationSpec(
                operation="image_crop",
                label="Crop Image",
                description="Crop an image to validated pixel bounding box coordinates (left, top, right, bottom).",
                engine=self.name,
                category=FileCategory.IMAGE,
                input_formats=("jpg", "png", "webp", "heic", "tiff"),
                output_format="same_as_input",
                required_dependencies=("pillow",),
                conditional_dependencies={"heic": ("pillow-heif",)},
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(name="left", type="integer", required=True, default=0, description="Left X coordinate (>= 0)."),
                    ParameterDefinition(name="top", type="integer", required=True, default=0, description="Top Y coordinate (>= 0)."),
                    ParameterDefinition(name="right", type="integer", required=True, default=100, description="Right X coordinate (> left, <= width)."),
                    ParameterDefinition(name="bottom", type="integer", required=True, default=100, description="Bottom Y coordinate (> top, <= height)."),
                ),
            ),
            OperationSpec(
                operation="image_rotate",
                label="Rotate Image",
                description="Rotate an image clockwise by an angle (-359 to 359 degrees; exact transpose for 90/180/270).",
                engine=self.name,
                category=FileCategory.IMAGE,
                input_formats=("jpg", "png", "webp", "heic", "tiff"),
                output_format="same_as_input",
                required_dependencies=("pillow",),
                conditional_dependencies={"heic": ("pillow-heif",)},
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(
                        name="angle",
                        type="integer",
                        required=True,
                        default=90,
                        description="Clockwise rotation angle in degrees (-359 to 359, non-zero).",
                    ),
                    ParameterDefinition(
                        name="background_color",
                        type="string",
                        required=False,
                        default="#FFFFFF",
                        description="Fill color for expanded corners on non-90-degree JPEG rotations.",
                    ),
                ),
            ),
            OperationSpec(
                operation="image_flip",
                label="Flip Image",
                description="Mirror an image horizontally or vertically.",
                engine=self.name,
                category=FileCategory.IMAGE,
                input_formats=("jpg", "png", "webp", "heic", "tiff"),
                output_format="same_as_input",
                required_dependencies=("pillow",),
                conditional_dependencies={"heic": ("pillow-heif",)},
                resource_tier="light",
                parameters=(
                    ParameterDefinition(
                        name="direction",
                        type="string",
                        required=True,
                        default="horizontal",
                        description="Mirror axis ('horizontal' or 'vertical').",
                        options=("horizontal", "vertical"),
                    ),
                ),
            ),
            # E. Image Utilities
            OperationSpec(
                operation="image_metadata",
                label="Inspect Image Metadata",
                description="Extract format, pixel dimensions, color mode, file size, DPI, alpha state, and safe EXIF tags.",
                engine=self.name,
                category=FileCategory.IMAGE,
                input_formats=("jpg", "png", "webp", "heic", "tiff"),
                output_format="json",
                required_dependencies=("pillow",),
                conditional_dependencies={"heic": ("pillow-heif",)},
                resource_tier="light",
            ),
            OperationSpec(
                operation="image_strip_exif",
                label="Remove EXIF Metadata",
                description="Bake EXIF orientation into pixels and strip EXIF/metadata chunks for privacy.",
                engine=self.name,
                category=FileCategory.IMAGE,
                input_formats=("jpg", "png", "webp", "heic", "tiff"),
                output_format="same_as_input",
                required_dependencies=("pillow",),
                conditional_dependencies={"heic": ("pillow-heif",)},
                resource_tier="light",
            ),
            OperationSpec(
                operation="image_to_pdf",
                label="Convert Image to PDF",
                description="Convert an image into a single-page PDF document preserving visual orientation.",
                engine=self.name,
                category=FileCategory.IMAGE,
                input_formats=("jpg", "png", "webp", "heic", "tiff"),
                output_format="pdf",
                required_dependencies=("pillow", "pymupdf"),
                conditional_dependencies={"heic": ("pillow-heif",)},
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(
                        name="page_size",
                        type="string",
                        required=False,
                        default="fit",
                        description="PDF page sizing ('fit' matches image aspect/DPI, or 'a4' / 'letter').",
                        options=("fit", "a4", "letter"),
                    ),
                ),
            ),
            OperationSpec(
                operation="image_watermark",
                label="Watermark Image",
                description="Overlay a configurable text watermark with custom position, opacity, font size, and color.",
                engine=self.name,
                category=FileCategory.IMAGE,
                input_formats=("jpg", "png", "webp", "heic", "tiff"),
                output_format="same_as_input",
                required_dependencies=("pillow",),
                conditional_dependencies={"heic": ("pillow-heif",)},
                resource_tier="standard",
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
                        description="Watermark placement.",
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
                operation="image_filter",
                label="Apply Image Filters & Adjustments",
                description="Apply lightweight presets (grayscale, sepia, blur, sharpen, invert) and brightness/contrast/saturation/sharpness adjustments.",
                engine=self.name,
                category=FileCategory.IMAGE,
                input_formats=("jpg", "png", "webp", "heic", "tiff"),
                output_format="same_as_input",
                required_dependencies=("pillow",),
                conditional_dependencies={"heic": ("pillow-heif",)},
                resource_tier="standard",
                parameters=(
                    ParameterDefinition(
                        name="preset",
                        type="string",
                        required=False,
                        default="none",
                        description="Visual filter preset ('none', 'grayscale', 'sepia', 'blur', 'sharpen', 'invert').",
                        options=("none", "grayscale", "sepia", "blur", "sharpen", "invert"),
                    ),
                    ParameterDefinition(
                        name="brightness",
                        type="number",
                        required=False,
                        default=1.0,
                        description="Brightness multiplier (0.2 to 3.0; 1.0 unchanged).",
                    ),
                    ParameterDefinition(
                        name="contrast",
                        type="number",
                        required=False,
                        default=1.0,
                        description="Contrast multiplier (0.2 to 3.0; 1.0 unchanged).",
                    ),
                    ParameterDefinition(
                        name="saturation",
                        type="number",
                        required=False,
                        default=1.0,
                        description="Color saturation multiplier (0.0 to 3.0; 1.0 unchanged).",
                    ),
                    ParameterDefinition(
                        name="sharpness",
                        type="number",
                        required=False,
                        default=1.0,
                        description="Sharpness multiplier (0.0 to 3.0; 1.0 unchanged).",
                    ),
                ),
            ),
            OperationSpec(
                operation="images_to_gif",
                label="Create Animated GIF from Images",
                description="Combine 2 or more uploaded images into an animated GIF sequence.",
                engine=self.name,
                category=FileCategory.IMAGE,
                input_formats=("jpg", "png", "webp", "heic", "tiff"),
                output_format="gif",
                required_dependencies=("pillow",),
                conditional_dependencies={"heic": ("pillow-heif",)},
                resource_tier="standard",
                supports_multiple_inputs=True,
                min_inputs=2,
                max_inputs=50,
                parameters=(
                    ParameterDefinition(
                        name="frame_duration_ms",
                        type="integer",
                        required=False,
                        default=500,
                        description="Delay per frame in milliseconds (50 to 5000).",
                    ),
                    ParameterDefinition(
                        name="loop_count",
                        type="integer",
                        required=False,
                        default=0,
                        description="Animation loop count (0 = loop continuously).",
                    ),
                    ParameterDefinition(
                        name="max_width",
                        type="integer",
                        required=False,
                        default=640,
                        description="Maximum canvas width in pixels (64 to 1920).",
                    ),
                ),
            ),
            # Planned Future Advanced Image Utilities (not implemented yet)
            OperationSpec(
                operation="image_remove_background",
                label="Remove Background",
                description="Planned: Automatic subject segmentation and transparent background output.",
                engine=self.name,
                category=FileCategory.IMAGE,
                input_formats=("jpg", "png", "webp"),
                output_format="png",
                required_dependencies=("pillow",),
                resource_tier="heavy",
                premium_tier=PremiumTier.PRO,
                implemented=False,
            ),
            OperationSpec(
                operation="image_upscale",
                label="Upscale Image",
                description="Planned: High-resolution super-sampling for images.",
                engine=self.name,
                category=FileCategory.IMAGE,
                input_formats=("jpg", "png", "webp"),
                output_format="png",
                required_dependencies=("pillow",),
                resource_tier="heavy",
                premium_tier=PremiumTier.PRO,
                implemented=False,
            ),
        ]

    def list_operations(self) -> list[OperationSpec]:
        return list(self._specs)

    def check_dependencies(self) -> dict[str, DependencyStatusInfo]:
        return {
            "pillow": DependencyStatusInfo(
                name="pillow",
                available=True,
                required_for=[spec.operation for spec in self._specs],
                details="Pillow library installed and active.",
            ),
            "pymupdf": DependencyStatusInfo(
                name="pymupdf",
                available=PYMUPDF_AVAILABLE,
                required_for=["image_to_pdf"],
                details=(
                    "PyMuPDF library available for image-to-PDF rendering."
                    if PYMUPDF_AVAILABLE
                    else "PyMuPDF is not installed; image_to_pdf is unavailable."
                ),
            ),
            "pillow-heif": DependencyStatusInfo(
                name="pillow-heif",
                available=HEIF_AVAILABLE,
                required_for=[
                    "heic_to_jpg",
                    "heic_to_png",
                    "image_resize",
                    "image_crop",
                    "image_rotate",
                    "image_flip",
                    "image_metadata",
                    "image_strip_exif",
                    "image_to_pdf",
                    "image_watermark",
                    "image_filter",
                    "images_to_gif",
                ],
                details=(
                    "pillow-heif library available for HEIC/HEIF decoding and encoding."
                    if HEIF_AVAILABLE
                    else "pillow-heif is not installed; HEIC/HEIF conversion and shared HEIC operations are unavailable."
                ),
            ),
        }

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
                f"Image operation '{operation}' is planned for a future release and is not yet active."
            )

        params = dict(parameters or {})
        meta = input_metadata or {}

        if operation in {"png_to_jpg", "heic_to_jpg", "webp_to_jpg", "tiff_to_jpg"}:
            quality = self._parse_int(params.get("quality", 90), "quality")
            if quality < 1 or quality > 100:
                raise InvalidParametersError("Parameter 'quality' must be between 1 and 100.")
            bg = str(params.get("background_color") or "#FFFFFF").strip()
            parse_rgb_background(bg)
            return {"quality": quality, "background_color": bg}

        if operation == "png_to_webp":
            quality = self._parse_int(params.get("quality", 85), "quality")
            if quality < 1 or quality > 100:
                raise InvalidParametersError("Parameter 'quality' must be between 1 and 100.")
            lossless = self._parse_bool(params.get("lossless"), False)
            return {"quality": quality, "lossless": lossless}

        if operation == "jpg_to_webp":
            quality = self._parse_int(params.get("quality", 85), "quality")
            if quality < 1 or quality > 100:
                raise InvalidParametersError("Parameter 'quality' must be between 1 and 100.")
            return {"quality": quality}

        if operation == "image_compress":
            quality = self._parse_int(params.get("quality", 80), "quality")
            if quality < 1 or quality > 100:
                raise InvalidParametersError("Parameter 'quality' must be between 1 and 100.")
            optimize = self._parse_bool(params.get("optimize"), True)
            lossless = self._parse_bool(params.get("lossless"), False)
            return {"quality": quality, "optimize": optimize, "lossless": lossless}

        if operation == "image_resize":
            raw_w = params.get("width")
            raw_h = params.get("height")
            raw_pct = params.get("scale_percent")
            width = self._parse_int(raw_w, "width") if raw_w not in (None, "") else None
            height = self._parse_int(raw_h, "height") if raw_h not in (None, "") else None
            if raw_pct not in (None, ""):
                try:
                    scale_percent = float(raw_pct)
                except (TypeError, ValueError) as exc:
                    raise InvalidParametersError("Parameter 'scale_percent' must be a number.") from exc
            else:
                scale_percent = None

            maintain_aspect = self._parse_bool(params.get("maintain_aspect_ratio"), True)
            resampling = str(params.get("resampling") or "lanczos").lower().strip()
            if resampling not in {"lanczos", "bicubic", "bilinear", "nearest"}:
                raise InvalidParametersError(
                    "Parameter 'resampling' must be 'lanczos', 'bicubic', 'bilinear', or 'nearest'."
                )

            orig_w = meta.get("display_width") or meta.get("width")
            orig_h = meta.get("display_height") or meta.get("height")
            if isinstance(orig_w, int) and isinstance(orig_h, int) and orig_w > 0 and orig_h > 0:
                self._ops.compute_resize_dimensions(
                    orig_w=orig_w,
                    orig_h=orig_h,
                    width=width,
                    height=height,
                    scale_percent=scale_percent,
                    maintain_aspect_ratio=maintain_aspect,
                )
            else:
                if scale_percent is None and width is None and height is None:
                    raise InvalidParametersError("Provide 'scale_percent', 'width', or 'height'.")

            return {
                "width": width,
                "height": height,
                "scale_percent": scale_percent,
                "maintain_aspect_ratio": maintain_aspect,
                "resampling": resampling,
            }

        if operation == "image_crop":
            for req in ("left", "top", "right", "bottom"):
                if req not in params or params[req] is None or params[req] == "":
                    raise InvalidParametersError(f"Parameter '{req}' is required for image_crop.")
            left = self._parse_int(params["left"], "left")
            top = self._parse_int(params["top"], "top")
            right = self._parse_int(params["right"], "right")
            bottom = self._parse_int(params["bottom"], "bottom")
            if left < 0 or top < 0 or right <= left or bottom <= top:
                raise InvalidParametersError(
                    "Invalid crop coordinates: require 0 <= left < right and 0 <= top < bottom."
                )
            disp_w = meta.get("display_width") or meta.get("width")
            disp_h = meta.get("display_height") or meta.get("height")
            if isinstance(disp_w, int) and isinstance(disp_h, int):
                if right > disp_w or bottom > disp_h:
                    raise InvalidParametersError(
                        f"Crop box ({left}, {top}, {right}, {bottom}) exceeds image bounds ({disp_w}x{disp_h}).",
                        details={"image_width": disp_w, "image_height": disp_h},
                    )
            return {"left": left, "top": top, "right": right, "bottom": bottom}

        if operation == "image_rotate":
            if "angle" not in params or params["angle"] is None or params["angle"] == "":
                raise InvalidParametersError("Parameter 'angle' is required for image_rotate.")
            angle = self._parse_int(params["angle"], "angle")
            if angle == 0 or angle < -359 or angle > 359:
                raise InvalidParametersError("Parameter 'angle' must be a non-zero integer between -359 and 359.")
            bg = str(params.get("background_color") or "#FFFFFF").strip()
            parse_rgb_background(bg)
            return {"angle": angle, "background_color": bg}

        if operation == "image_flip":
            direction = str(params.get("direction") or "horizontal").lower().strip()
            if direction not in {"horizontal", "vertical"}:
                raise InvalidParametersError("Parameter 'direction' must be 'horizontal' or 'vertical'.")
            return {"direction": direction}

        if operation == "image_to_pdf":
            page_size = str(params.get("page_size") or "fit").lower().strip()
            if page_size not in {"fit", "a4", "letter"}:
                raise InvalidParametersError("Parameter 'page_size' must be 'fit', 'a4', or 'letter'.")
            return {"page_size": page_size}

        if operation == "image_watermark":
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

        if operation == "image_filter":
            preset = str(params.get("preset") or "none").lower().strip()
            if preset not in {"none", "grayscale", "sepia", "blur", "sharpen", "invert"}:
                raise InvalidParametersError(
                    "Parameter 'preset' must be 'none', 'grayscale', 'sepia', 'blur', 'sharpen', or 'invert'."
                )
            brightness = self._parse_float(params.get("brightness", 1.0), "brightness")
            if brightness < 0.2 or brightness > 3.0:
                raise InvalidParametersError("Parameter 'brightness' must be between 0.2 and 3.0.")
            contrast = self._parse_float(params.get("contrast", 1.0), "contrast")
            if contrast < 0.2 or contrast > 3.0:
                raise InvalidParametersError("Parameter 'contrast' must be between 0.2 and 3.0.")
            saturation = self._parse_float(params.get("saturation", 1.0), "saturation")
            if saturation < 0.0 or saturation > 3.0:
                raise InvalidParametersError("Parameter 'saturation' must be between 0.0 and 3.0.")
            sharpness = self._parse_float(params.get("sharpness", 1.0), "sharpness")
            if sharpness < 0.0 or sharpness > 3.0:
                raise InvalidParametersError("Parameter 'sharpness' must be between 0.0 and 3.0.")
            return {
                "preset": preset,
                "brightness": brightness,
                "contrast": contrast,
                "saturation": saturation,
                "sharpness": sharpness,
            }

        if operation == "images_to_gif":
            if additional_input_count < 1:
                raise InvalidParametersError("Creating an animated GIF requires at least 2 uploaded images.")
            total_frames = 1 + additional_input_count
            if total_frames > 50:
                raise InvalidParametersError("Animated GIF creation supports at most 50 input images per job.")
            frame_duration_ms = self._parse_int(params.get("frame_duration_ms", 500), "frame_duration_ms")
            if frame_duration_ms < 50 or frame_duration_ms > 5000:
                raise InvalidParametersError("Parameter 'frame_duration_ms' must be between 50 and 5000.")
            loop_count = self._parse_int(params.get("loop_count", 0), "loop_count")
            if loop_count < 0 or loop_count > 100:
                raise InvalidParametersError("Parameter 'loop_count' must be between 0 and 100.")
            max_width = self._parse_int(params.get("max_width", 640), "max_width")
            if max_width < 64 or max_width > 1920:
                raise InvalidParametersError("Parameter 'max_width' must be between 64 and 1920.")
            return {
                "frame_duration_ms": frame_duration_ms,
                "loop_count": loop_count,
                "max_width": max_width,
            }

        return {}

    def execute(self, task: EngineExecutionInput) -> EngineExecutionOutput:
        op = task.operation
        task.progress_callback(15, f"Starting {op}")

        if task.cancel_check():
            raise UnsupportedConversionError("Job was cancelled prior to execution.")

        conversion_targets: dict[str, tuple[str, str]] = {
            "png_to_jpg": ("png", "jpg"),
            "jpg_to_png": ("jpg", "png"),
            "webp_to_png": ("webp", "png"),
            "webp_to_jpg": ("webp", "jpg"),
            "png_to_webp": ("png", "webp"),
            "jpg_to_webp": ("jpg", "webp"),
            "heic_to_jpg": ("heic", "jpg"),
            "heic_to_png": ("heic", "png"),
            "tiff_to_png": ("tiff", "png"),
            "tiff_to_jpg": ("tiff", "jpg"),
        }

        if op in conversion_targets:
            expected_src, target_fmt = conversion_targets[op]
            if task.primary_format != expected_src:
                raise UnsupportedConversionError(
                    f"Operation '{op}' requires {expected_src.upper()} input, got '{task.primary_format}'."
                )
            task.progress_callback(45, f"Converting {expected_src.upper()} to {target_fmt.upper()}")
            out_path, meta = self._ops.convert_format(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                source_format=task.primary_format,
                target_format=target_fmt,
                quality=int(task.parameters.get("quality", 90 if target_fmt == "jpg" else 85)),
                background_color=str(task.parameters.get("background_color", "#FFFFFF")),
                lossless=bool(task.parameters.get("lossless", False)),
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format=target_fmt,
                output_mime=_OUTPUT_MIME_BY_FORMAT[target_fmt],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "image_compress":
            task.progress_callback(45, f"Compressing {task.primary_format.upper()} image")
            out_path, meta = self._ops.compress_image(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                source_format=task.primary_format,
                quality=int(task.parameters.get("quality", 80)),
                optimize=bool(task.parameters.get("optimize", True)),
                lossless=bool(task.parameters.get("lossless", False)),
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format=task.primary_format,
                output_mime=_OUTPUT_MIME_BY_FORMAT[task.primary_format],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "image_resize":
            task.progress_callback(45, "Resizing image")
            out_path, meta = self._ops.resize_image(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                source_format=task.primary_format,
                width=task.parameters.get("width"),
                height=task.parameters.get("height"),
                scale_percent=task.parameters.get("scale_percent"),
                maintain_aspect_ratio=bool(task.parameters.get("maintain_aspect_ratio", True)),
                resampling=str(task.parameters.get("resampling", "lanczos")),
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format=task.primary_format,
                output_mime=_OUTPUT_MIME_BY_FORMAT[task.primary_format],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "image_crop":
            task.progress_callback(45, "Cropping image")
            out_path, meta = self._ops.crop_image(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                source_format=task.primary_format,
                left=int(task.parameters["left"]),
                top=int(task.parameters["top"]),
                right=int(task.parameters["right"]),
                bottom=int(task.parameters["bottom"]),
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format=task.primary_format,
                output_mime=_OUTPUT_MIME_BY_FORMAT[task.primary_format],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "image_rotate":
            task.progress_callback(45, "Rotating image")
            out_path, meta = self._ops.rotate_image(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                source_format=task.primary_format,
                angle=int(task.parameters["angle"]),
                background_color=str(task.parameters.get("background_color", "#FFFFFF")),
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format=task.primary_format,
                output_mime=_OUTPUT_MIME_BY_FORMAT[task.primary_format],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "image_flip":
            task.progress_callback(45, "Flipping image")
            out_path, meta = self._ops.flip_image(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                source_format=task.primary_format,
                direction=str(task.parameters.get("direction", "horizontal")),
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format=task.primary_format,
                output_mime=_OUTPUT_MIME_BY_FORMAT[task.primary_format],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "image_metadata":
            task.progress_callback(50, "Extracting image metadata")
            out_path, meta = self._ops.extract_metadata(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                source_format=task.primary_format,
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="json",
                output_mime=_OUTPUT_MIME_BY_FORMAT["json"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "image_strip_exif":
            task.progress_callback(50, "Stripping EXIF metadata from image")
            out_path, meta = self._ops.strip_exif(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                source_format=task.primary_format,
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format=task.primary_format,
                output_mime=_OUTPUT_MIME_BY_FORMAT[task.primary_format],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "image_to_pdf":
            task.progress_callback(50, "Converting image to PDF")
            out_path, meta = self._ops.image_to_pdf(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                source_format=task.primary_format,
                page_size=str(task.parameters.get("page_size", "fit")),
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="pdf",
                output_mime=_OUTPUT_MIME_BY_FORMAT["pdf"],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "image_watermark":
            task.progress_callback(45, "Applying watermark to image")
            p = task.parameters
            out_path, meta = self._ops.watermark_image(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                source_format=task.primary_format,
                text=str(p["text"]),
                position=str(p.get("position", "bottom_right")),
                opacity=float(p.get("opacity", 0.45)),
                font_size=int(p.get("font_size", 32)),
                color=str(p.get("color", "#FFFFFF")),
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format=task.primary_format,
                output_mime=_OUTPUT_MIME_BY_FORMAT[task.primary_format],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "image_filter":
            task.progress_callback(45, "Applying filters to image")
            p = task.parameters
            out_path, meta = self._ops.filter_image(
                input_path=task.primary_input_path,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                source_format=task.primary_format,
                preset=str(p.get("preset", "none")),
                brightness=float(p.get("brightness", 1.0)),
                contrast=float(p.get("contrast", 1.0)),
                saturation=float(p.get("saturation", 1.0)),
                sharpness=float(p.get("sharpness", 1.0)),
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format=task.primary_format,
                output_mime=_OUTPUT_MIME_BY_FORMAT[task.primary_format],
                output_filename=out_path.name,
                metadata=meta,
            )

        if op == "images_to_gif":
            if len(task.additional_inputs) < 1:
                raise InvalidParametersError("Creating an animated GIF requires at least 2 uploaded images.")
            task.progress_callback(45, f"Building animated GIF from {1 + len(task.additional_inputs)} images")
            p = task.parameters
            items = [
                (task.primary_input_path, task.primary_format),
                *((path, fmt) for path, _orig, fmt in task.additional_inputs),
            ]
            out_path, meta = self._ops.images_to_gif(
                input_items=items,
                workdir=task.workdir,
                original_name=task.primary_original_name,
                frame_duration_ms=int(p.get("frame_duration_ms", 500)),
                loop_count=int(p.get("loop_count", 0)),
                max_width=int(p.get("max_width", 640)),
                cancel_check=task.cancel_check,
            )
            return EngineExecutionOutput(
                output_path=out_path,
                output_format="gif",
                output_mime=_OUTPUT_MIME_BY_FORMAT["gif"],
                output_filename=out_path.name,
                metadata=meta,
            )

        raise UnsupportedConversionError(
            f"Image operation '{op}' is planned for a future release and is not yet active."
        )
