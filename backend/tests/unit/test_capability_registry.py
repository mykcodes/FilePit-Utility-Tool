"""Unit tests for the centralized Capability & Engine Registry."""

from __future__ import annotations

import sys
from pathlib import Path

from app.config import Settings
from app.core.constants import AvailabilityStatus
from app.engines.documents.libreoffice import LibreOfficeConverter
from app.engines.media.engine import MediaProcessingEngine
from app.engines.registry import create_default_registry


def test_registry_resolves_capabilities_dynamically_by_format(test_settings: Settings) -> None:
    registry = create_default_registry(test_settings)

    pdf_avail, pdf_unavail = registry.resolve_for_format("pdf")
    pdf_ops = {item.spec.operation for item in pdf_avail}
    assert {
        "pdf_to_docx",
        "pdf_to_txt",
        "pdf_to_png",
        "pdf_to_jpg",
        "pdf_merge",
        "pdf_split",
        "pdf_metadata",
    }.issubset(pdf_ops)

    # Planned AI capabilities appear in unavailable with availability_status == "planned"
    ai_ops = {item.spec.operation: item for item in pdf_unavail}
    assert "ai_summarize_document" in ai_ops
    assert ai_ops["ai_summarize_document"].availability_status == AvailabilityStatus.PLANNED
    assert ai_ops["ai_summarize_document"].available is False

    # PNG exposes implemented Image Engine operations and planned Pro operations
    img_avail, img_unavail = registry.resolve_for_format("png")
    avail_img_ops = {item.spec.operation for item in img_avail}
    unavail_img_ops = {item.spec.operation: item for item in img_unavail}
    assert {
        "png_to_jpg",
        "png_to_webp",
        "image_compress",
        "image_resize",
        "image_crop",
        "image_rotate",
        "image_flip",
        "image_metadata",
        "image_strip_exif",
        "image_to_pdf",
    }.issubset(avail_img_ops)
    assert "image_remove_background" in unavail_img_ops
    assert unavail_img_ops["image_remove_background"].availability_status == AvailabilityStatus.PLANNED
    assert "image_upscale" in unavail_img_ops
    assert unavail_img_ops["image_upscale"].availability_status == AvailabilityStatus.PLANNED

    # MP4 exposes active Video Engine operations (including video_to_gif and new ops) when FFmpeg is present
    mp4_avail, _mp4_unavail = registry.resolve_for_format("mp4")
    if registry.get_dependency_statuses()["ffmpeg"].available:
        mp4_avail_ops = {item.spec.operation for item in mp4_avail}
        assert {
            "mp4_to_webm",
            "video_compress",
            "video_trim",
            "video_to_mp3",
            "video_thumbnail",
            "video_metadata",
            "video_to_gif",
            "video_mute",
            "video_resize",
            "video_watermark",
            "video_merge",
            "video_extract_frames",
        }.issubset(mp4_avail_ops)


def test_libreoffice_availability_reflects_executable_presence(
    tmp_path: Path,
    test_settings: Settings,
    monkeypatch,
) -> None:
    # Point to non-existent path and suppress PATH/standard/registry discovery -> accurately unavailable
    monkeypatch.setattr("app.engines.documents.libreoffice.shutil.which", lambda _cmd: None)
    monkeypatch.setattr("app.engines.documents.libreoffice._COMMON_SOFFICE_LOCATIONS", ())
    monkeypatch.setattr("app.engines.documents.libreoffice._discover_windows_registry_soffice", lambda: None)
    missing_settings = test_settings.model_copy(update={"libreoffice_path": None})

    reg_missing = create_default_registry(missing_settings)
    docx_avail, docx_unavail = reg_missing.resolve_for_format("docx")
    avail_names = {i.spec.operation for i in docx_avail}
    unavail_map = {i.spec.operation: i for i in docx_unavail}

    assert "docx_to_txt" in avail_names
    assert "docx_metadata" in avail_names
    assert "docx_to_pdf" in unavail_map
    assert unavail_map["docx_to_pdf"].available is False
    assert unavail_map["docx_to_pdf"].availability_status == AvailabilityStatus.UNAVAILABLE
    assert "libreoffice" in unavail_map["docx_to_pdf"].missing_dependencies

    # Now simulate an existing executable file
    fake_soffice = tmp_path / "soffice.exe"
    fake_soffice.write_bytes(b"stub")
    present_settings = test_settings.model_copy(update={"libreoffice_path": str(fake_soffice)})
    reg_present = create_default_registry(present_settings)
    docx_avail_present, _ = reg_present.resolve_for_format("docx")
    assert "docx_to_pdf" in {i.spec.operation for i in docx_avail_present}

    conv = LibreOfficeConverter(present_settings)
    cmd = conv.build_command(
        executable=fake_soffice,
        profile_dir=tmp_path / "profile",
        output_dir=tmp_path / "out dir",
        input_path=tmp_path / "My Résumé 2026.docx",
    )
    assert cmd[0] == str(fake_soffice)
    assert "--headless" in cmd
    assert any(arg.startswith("-env:UserInstallation=file://") for arg in cmd)
    assert cmd[-1].endswith("My Résumé 2026.docx")


def test_ffmpeg_discovery_supports_registry_path_directory_and_missing(
    tmp_path: Path,
    test_settings: Settings,
    monkeypatch,
) -> None:
    exe_suffix = ".exe" if sys.platform == "win32" else ""
    monkeypatch.setattr("app.engines.media.discovery.shutil.which", lambda _cmd: None)
    monkeypatch.setattr("app.engines.media.discovery._iter_windows_registry_path_dirs", lambda: [])
    monkeypatch.setattr("app.engines.media.discovery._discover_windows_registry_app_path", lambda _exe, _names: None)
    monkeypatch.setattr("app.engines.media.discovery._common_binary_locations", lambda _base: ())

    # 1. Missing when unset and absent from PATH, registry, and standard locations
    missing_engine = MediaProcessingEngine(test_settings.model_copy(update={"ffmpeg_path": None, "ffprobe_path": None}))
    assert missing_engine.discover_ffmpeg() is None
    assert missing_engine.discover_ffprobe() is None
    missing_dep = missing_engine.check_dependencies()["ffmpeg"]
    assert missing_dep.available is False
    assert missing_dep.executable_found is False

    # 2. Invalid explicit FFMPEG_PATH does not silently fall back
    invalid_engine = MediaProcessingEngine(
        test_settings.model_copy(update={"ffmpeg_path": str(tmp_path / "does_not_exist" / f"ffmpeg{exe_suffix}")})
    )
    assert invalid_engine.discover_ffmpeg() is None
    invalid_dep = invalid_engine.check_dependencies()["ffmpeg"]
    assert invalid_dep.available is False
    assert "FFMPEG_PATH" in invalid_dep.details

    # 3. Directory override discovers nested bin/ffmpeg + sibling ffprobe
    custom_root = tmp_path / "custom_ffmpeg"
    custom_bin = custom_root / "bin"
    custom_bin.mkdir(parents=True)
    ffmpeg_bin = custom_bin / f"ffmpeg{exe_suffix}"
    ffprobe_bin = custom_bin / f"ffprobe{exe_suffix}"
    ffmpeg_bin.write_bytes(b"stub-ffmpeg")
    ffprobe_bin.write_bytes(b"stub-ffprobe")

    dir_engine = MediaProcessingEngine(test_settings.model_copy(update={"ffmpeg_path": str(custom_root), "ffprobe_path": None}))
    assert dir_engine.discover_ffmpeg() == ffmpeg_bin
    assert dir_engine.discover_ffprobe() == ffprobe_bin
    dir_dep = dir_engine.check_dependencies()["ffmpeg"]
    assert dir_dep.available is True
    assert dir_dep.executable_found is True
    assert ffprobe_bin.name in dir_dep.details

    # 4. Windows Registry PATH fallback catches PATH additions even when process PATH is stale
    reg_bin = tmp_path / "reg_ffmpeg" / "bin"
    reg_bin.mkdir(parents=True)
    reg_ffmpeg = reg_bin / f"ffmpeg{exe_suffix}"
    reg_ffprobe = reg_bin / f"ffprobe{exe_suffix}"
    reg_ffmpeg.write_bytes(b"reg-ffmpeg")
    reg_ffprobe.write_bytes(b"reg-ffprobe")

    monkeypatch.setattr("app.engines.media.discovery._iter_windows_registry_path_dirs", lambda: [reg_bin])
    reg_engine = MediaProcessingEngine(test_settings.model_copy(update={"ffmpeg_path": None, "ffprobe_path": None}))
    assert reg_engine.discover_ffmpeg() == reg_ffmpeg
    assert reg_engine.discover_ffprobe() == reg_ffprobe
    assert reg_engine.check_dependencies()["ffmpeg"].available is True
