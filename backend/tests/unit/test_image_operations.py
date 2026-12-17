"""Unit tests for ImageOperations dimension math, color parsing, timeouts, and HEIF availability."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from app.config import Settings
from app.core.constants import AvailabilityStatus
from app.core.exceptions import InvalidParametersError, ProcessingTimeoutError
from app.engines.images.engine import ImageProcessingEngine
from app.engines.images.operations import ImageOperations, parse_rgb_background
from app.engines.registry import EngineRegistry


def test_resize_dimension_calculation_and_bounds() -> None:
    ops = ImageOperations(max_pixels=1_000_000, max_dimension=2000, timeout_seconds=10)

    # Fit inside box while maintaining aspect ratio (1000x500 -> fit 400x400 => 400x200)
    assert ops.compute_resize_dimensions(
        orig_w=1000, orig_h=500, width=400, height=400, scale_percent=None, maintain_aspect_ratio=True
    ) == (400, 200)

    # Single dimension locks aspect ratio
    assert ops.compute_resize_dimensions(
        orig_w=1000, orig_h=500, width=250, height=None, scale_percent=None, maintain_aspect_ratio=True
    ) == (250, 125)
    assert ops.compute_resize_dimensions(
        orig_w=1000, orig_h=500, width=None, height=100, scale_percent=None, maintain_aspect_ratio=True
    ) == (200, 100)

    # Unlocked aspect ratio requires both
    assert ops.compute_resize_dimensions(
        orig_w=1000, orig_h=500, width=300, height=300, scale_percent=None, maintain_aspect_ratio=False
    ) == (300, 300)
    with pytest.raises(InvalidParametersError):
        ops.compute_resize_dimensions(
            orig_w=1000, orig_h=500, width=300, height=None, scale_percent=None, maintain_aspect_ratio=False
        )

    # Percentage scaling
    assert ops.compute_resize_dimensions(
        orig_w=800, orig_h=600, width=None, height=None, scale_percent=50, maintain_aspect_ratio=True
    ) == (400, 300)

    # Conflicting / zero / oversized rejections
    with pytest.raises(InvalidParametersError):
        ops.compute_resize_dimensions(
            orig_w=800, orig_h=600, width=400, height=None, scale_percent=50, maintain_aspect_ratio=True
        )
    with pytest.raises(InvalidParametersError):
        ops.compute_resize_dimensions(
            orig_w=10, orig_h=10, width=None, height=None, scale_percent=1, maintain_aspect_ratio=True
        )
    with pytest.raises(InvalidParametersError):
        ops.compute_resize_dimensions(
            orig_w=1500, orig_h=1500, width=1500, height=1500, scale_percent=None, maintain_aspect_ratio=False
        )


def test_background_color_parser() -> None:
    assert parse_rgb_background("#FFFFFF") == (255, 255, 255)
    assert parse_rgb_background("#0f0") == (0, 255, 0)
    assert parse_rgb_background("black") == (0, 0, 0)
    with pytest.raises(InvalidParametersError):
        parse_rgb_background("not-a-color")
    with pytest.raises(InvalidParametersError):
        parse_rgb_background("rgba(0,0,0,0)")


def test_image_operation_timeout_raises_processing_timeout() -> None:
    ops = ImageOperations(max_pixels=1_000_000, max_dimension=2000, timeout_seconds=1)

    def _slow():
        time.sleep(1.4)
        return Path("unused"), {}

    with pytest.raises(ProcessingTimeoutError):
        ops._run_with_timeout(_slow)


def test_heif_dependency_reporting_when_absent(test_settings: Settings, monkeypatch) -> None:
    monkeypatch.setattr("app.engines.images.engine.HEIF_AVAILABLE", False)
    registry = EngineRegistry()
    registry.register_engine(ImageProcessingEngine(test_settings))
    avail, unavail = registry.resolve_for_format("heic")
    unavail_map = {item.spec.operation: item for item in unavail}
    assert "heic_to_jpg" in unavail_map
    assert "heic_to_png" in unavail_map
    assert unavail_map["heic_to_jpg"].availability_status == AvailabilityStatus.UNAVAILABLE
    assert "pillow-heif" in unavail_map["heic_to_jpg"].missing_dependencies
