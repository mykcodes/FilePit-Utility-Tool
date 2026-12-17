"""Unit tests for file signature detection, MIME validation, and mismatch rejection."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import Settings
from app.core.constants import ErrorCode, FileCategory
from app.core.exceptions import FileRejectedError
from app.services.file_detection import FileDetectionService
from app.services.file_validation import FileValidationService
from tests.fixtures.builders import (
    has_ffmpeg_and_ffprobe,
    make_audio_bytes,
    make_docx_bytes,
    make_encrypted_pdf_bytes,
    make_jpg_bytes,
    make_pdf_bytes,
    make_png_bytes,
    make_pptx_bytes,
    make_unknown_codec_wav_bytes,
    make_video_bytes,
    make_webp_bytes,
    make_xlsx_bytes,
    make_zero_duration_wav_bytes,
)


def _detect_and_validate(
    tmp_path: Path,
    settings: Settings,
    filename: str,
    content: bytes,
    declared_mime: str | None = None,
):
    target = tmp_path / "payload.bin"
    target.write_bytes(content)
    detector = FileDetectionService(settings)
    validator = FileValidationService(settings)
    detected = detector.detect(target, filename)
    validator.validate_detected_file(detected=detected, declared_mime=declared_mime)
    return detected


def test_detects_document_formats_accurately(tmp_path: Path, test_settings: Settings) -> None:
    pdf_info = _detect_and_validate(
        tmp_path,
        test_settings,
        "report.pdf",
        make_pdf_bytes(["Page one"], title="Test PDF", author="Engineer"),
        "application/pdf",
    )
    assert pdf_info.detected_format == "pdf"
    assert pdf_info.detected_mime == "application/pdf"
    assert pdf_info.category == FileCategory.DOCUMENT
    assert pdf_info.metadata["page_count"] == 1
    assert pdf_info.metadata["title"] == "Test PDF"
    assert pdf_info.is_supported is True

    docx_info = _detect_and_validate(
        tmp_path,
        test_settings,
        "memo.docx",
        make_docx_bytes(["Paragraph A", "Paragraph B"], title="Memo"),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    assert docx_info.detected_format == "docx"
    assert docx_info.metadata["paragraph_count"] == 2
    assert docx_info.is_supported is True

    pptx_info = _detect_and_validate(
        tmp_path,
        test_settings,
        "deck.pptx",
        make_pptx_bytes(["Slide 1", "Slide 2"]),
    )
    assert pptx_info.detected_format == "pptx"
    assert pptx_info.metadata["slide_count"] == 2

    xlsx_info = _detect_and_validate(
        tmp_path,
        test_settings,
        "ledger.xlsx",
        make_xlsx_bytes({"Q1": [["Item", "Amount"], ["Hosting", 42]]}),
    )
    assert xlsx_info.detected_format == "xlsx"
    assert xlsx_info.metadata["sheet_names"] == ["Q1"]

    csv_info = _detect_and_validate(
        tmp_path,
        test_settings,
        "data.csv",
        b"name,score\nAlice,95\nBob,88\n",
        "text/csv",
    )
    assert csv_info.detected_format == "csv"
    assert csv_info.metadata["row_count"] == 3
    assert csv_info.is_supported is True


def test_detects_images_and_media_with_accurate_support_flags(tmp_path: Path, test_settings: Settings) -> None:
    png_info = _detect_and_validate(tmp_path, test_settings, "photo.png", make_png_bytes(80, 40), "image/png")
    assert png_info.detected_format == "png"
    assert png_info.category == FileCategory.IMAGE
    assert png_info.metadata["width"] == 80
    assert png_info.metadata["height"] == 40
    assert png_info.is_supported is True

    jpg_info = _detect_and_validate(tmp_path, test_settings, "photo.jpeg", make_jpg_bytes(), "image/jpeg")
    assert jpg_info.detected_format == "jpg"
    assert jpg_info.category == FileCategory.IMAGE
    assert jpg_info.is_supported is True

    webp_info = _detect_and_validate(tmp_path, test_settings, "asset.webp", make_webp_bytes(), "image/webp")
    assert webp_info.detected_format == "webp"
    assert webp_info.is_supported is True

    # BMP image is recognized accurately but outside supported Phase 2 formats
    from tests.fixtures.builders import make_bmp_bytes
    bmp_info = _detect_and_validate(tmp_path, test_settings, "legacy.bmp", make_bmp_bytes(), "image/bmp")
    assert bmp_info.detected_format == "bmp"
    assert bmp_info.category == FileCategory.IMAGE
    assert bmp_info.is_supported is False

    # Valid MP4, MP3, WAV, M4A are detected and supported when FFmpeg/FFprobe exist
    if has_ffmpeg_and_ffprobe():
        mp4_info = _detect_and_validate(tmp_path, test_settings, "clip.mp4", make_video_bytes("mp4"), "video/mp4")
        assert mp4_info.detected_format == "mp4"
        assert mp4_info.category == FileCategory.VIDEO
        assert mp4_info.metadata["has_video"] is True
        assert mp4_info.is_supported is True

        m4a_info = _detect_and_validate(tmp_path, test_settings, "voice.m4a", make_audio_bytes("m4a"), "audio/x-m4a")
        assert m4a_info.detected_format == "aac"
        assert m4a_info.category == FileCategory.AUDIO
        assert m4a_info.metadata["media_subtype"] == "m4a"
        assert m4a_info.is_supported is True
    else:
        mp4_header = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
        mp4_info = _detect_and_validate(tmp_path, test_settings, "clip.mp4", mp4_header, "video/mp4")
        assert mp4_info.detected_format == "mp4"
        assert mp4_info.category == FileCategory.VIDEO
        assert mp4_info.is_supported is False


def test_detects_media_unsupported_when_ffmpeg_missing(tmp_path: Path, test_settings: Settings, monkeypatch) -> None:
    monkeypatch.setattr("app.services.file_detection.discover_ffmpeg", lambda _s: None)
    monkeypatch.setattr("app.services.file_detection.discover_ffprobe", lambda _s: None)
    mp4_header = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
    mp4_info = _detect_and_validate(tmp_path, test_settings, "clip.mp4", mp4_header, "video/mp4")
    assert mp4_info.detected_format == "mp4"
    assert mp4_info.is_supported is False


def test_rejects_extension_and_mime_mismatches(tmp_path: Path, test_settings: Settings) -> None:
    with pytest.raises(FileRejectedError) as exc_ext:
        _detect_and_validate(tmp_path, test_settings, "disguised.pdf", make_png_bytes())
    assert exc_ext.value.code == ErrorCode.EXTENSION_MISMATCH.value

    with pytest.raises(FileRejectedError) as exc_oo:
        _detect_and_validate(tmp_path, test_settings, "fake.docx", make_pdf_bytes(["Not a docx"]))
    assert exc_oo.value.code == ErrorCode.EXTENSION_MISMATCH.value

    with pytest.raises(FileRejectedError) as exc_mime:
        _detect_and_validate(
            tmp_path,
            test_settings,
            "photo.png",
            make_png_bytes(),
            declared_mime="application/pdf",
        )
    assert exc_mime.value.code == ErrorCode.MIME_MISMATCH.value


def test_rejects_executables_empty_and_corrupted_files(tmp_path: Path, test_settings: Settings) -> None:
    with pytest.raises(FileRejectedError) as exc_exe:
        _detect_and_validate(tmp_path, test_settings, "payload.pdf", b"MZ\x90\x00" + b"\x00" * 100)
    assert exc_exe.value.code == ErrorCode.INVALID_FILE.value

    with pytest.raises(FileRejectedError) as exc_empty:
        _detect_and_validate(tmp_path, test_settings, "empty.pdf", b"")
    assert exc_empty.value.code == ErrorCode.INVALID_FILE.value

    with pytest.raises(FileRejectedError) as exc_corrupt_pdf:
        _detect_and_validate(tmp_path, test_settings, "broken.pdf", b"%PDF-1.7\ncorrupted-garbage")
    assert exc_corrupt_pdf.value.code == ErrorCode.CORRUPTED_FILE.value

    enc_info = _detect_and_validate(tmp_path, test_settings, "locked.pdf", make_encrypted_pdf_bytes())
    assert enc_info.metadata["encrypted"] is True
    assert enc_info.is_supported is True
    assert "pdf_decrypt" in (enc_info.support_note or "")

    txt_info = _detect_and_validate(tmp_path, test_settings, "notes.txt", b"Plain text line 1\n", "text/plain")
    assert txt_info.detected_format == "txt"
    assert txt_info.is_supported is True

    if has_ffmpeg_and_ffprobe():
        with pytest.raises(FileRejectedError) as exc_corrupt_mp4:
            _detect_and_validate(
                tmp_path,
                test_settings,
                "broken.mp4",
                b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom",
                "video/mp4",
            )
        assert exc_corrupt_mp4.value.code == ErrorCode.CORRUPTED_FILE.value

        with pytest.raises(FileRejectedError) as exc_zero_wav:
            _detect_and_validate(tmp_path, test_settings, "empty_dur.wav", make_zero_duration_wav_bytes(), "audio/wav")
        assert exc_zero_wav.value.code == ErrorCode.CORRUPTED_FILE.value

        with pytest.raises(FileRejectedError) as exc_bad_codec:
            _detect_and_validate(tmp_path, test_settings, "unknown_codec.wav", make_unknown_codec_wav_bytes(), "audio/wav")
        assert exc_bad_codec.value.code == ErrorCode.UNSUPPORTED_FORMAT.value
