"""Programmatic fixture generators for valid, corrupted, and adversarial test files."""

from __future__ import annotations

import functools
import io
import shutil
import struct
import subprocess
import tempfile
import wave
import zipfile
import zlib
from pathlib import Path

from app.config import Settings
from app.engines.media.discovery import discover_ffmpeg, discover_ffprobe

import openpyxl
import pillow_heif
import pymupdf
from docx import Document as DocxDocument
from PIL import Image, ImageDraw
from pptx import Presentation

pillow_heif.register_heif_opener()


def make_pdf_bytes(pages: list[str], *, title: str | None = None, author: str | None = None) -> bytes:
    """Generate a valid PDF document in memory with specified page texts."""
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        page.insert_text((72, 72), text, fontsize=12)
    meta = {}
    if title:
        meta["title"] = title
    if author:
        meta["author"] = author
    if meta:
        doc.set_metadata(meta)
    data = doc.tobytes()
    doc.close()
    return data


def make_encrypted_pdf_bytes(text: str = "Secret PDF", password: str = "secret123") -> bytes:
    """Generate an encrypted password-protected PDF."""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text)
    data = doc.tobytes(
        encryption=pymupdf.PDF_ENCRYPT_AES_256,
        user_pw=password,
        owner_pw=password,
    )
    doc.close()
    return data


def make_docx_bytes(paragraphs: list[str], *, table_rows: list[list[str]] | None = None, title: str | None = None) -> bytes:
    """Generate a valid Word (.docx) file."""
    doc = DocxDocument()
    if title:
        doc.core_properties.title = title
    for p in paragraphs:
        doc.add_paragraph(p)
    if table_rows:
        cols = len(table_rows[0])
        table = doc.add_table(rows=len(table_rows), cols=cols)
        for r_idx, row in enumerate(table_rows):
            for c_idx, val in enumerate(row):
                table.cell(r_idx, c_idx).text = val
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def make_pptx_bytes(slides_text: list[str], *, title: str | None = None) -> bytes:
    """Generate a valid PowerPoint (.pptx) file."""
    prs = Presentation()
    if title:
        prs.core_properties.title = title
    blank_layout = prs.slide_layouts[1]
    for txt in slides_text:
        slide = prs.slides.add_slide(blank_layout)
        slide.shapes.title.text = txt
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def make_xlsx_bytes(sheets: dict[str, list[list[object]]], *, title: str | None = None) -> bytes:
    """Generate a valid Excel (.xlsx) workbook with named worksheets."""
    wb = openpyxl.Workbook()
    if title:
        wb.properties.title = title
    first = True
    for sheet_name, rows in sheets.items():
        if first:
            ws = wb.active
            ws.title = sheet_name
            first = False
        else:
            ws = wb.create_sheet(title=sheet_name)
        for row in rows:
            ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def make_png_bytes(width: int = 64, height: int = 48, color: tuple[int, int, int] = (30, 120, 220)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (width, height), color=color)
    img.save(buf, format="PNG")
    return buf.getvalue()


def make_jpg_bytes(width: int = 64, height: int = 48) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (width, height), color=(200, 90, 40))
    img.save(buf, format="JPEG")
    return buf.getvalue()


def make_webp_bytes(width: int = 32, height: int = 32, *, alpha: bool = False) -> bytes:
    buf = io.BytesIO()
    if alpha:
        img = Image.new("RGBA", (width, height), color=(0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.rectangle([4, 4, max(5, width - 5), max(5, height - 5)], fill=(40, 180, 90, 255))
    else:
        img = Image.new("RGB", (width, height), color=(40, 180, 90))
    img.save(buf, format="WEBP")
    return buf.getvalue()


def make_transparent_png_bytes(width: int = 80, height: int = 60) -> bytes:
    """Create RGBA PNG with transparent margin and solid green center square."""
    buf = io.BytesIO()
    img = Image.new("RGBA", (width, height), color=(0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rectangle([10, 10, width - 11, height - 11], fill=(20, 180, 70, 255))
    img.save(buf, format="PNG")
    return buf.getvalue()


def make_exif_oriented_jpeg_bytes(width: int = 80, height: int = 40, orientation: int = 6) -> bytes:
    """Create JPEG with asymmetric content, EXIF Orientation tag, and camera metadata."""
    img = Image.new("RGB", (width, height), color=(220, 220, 220))
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, width // 2 - 1, height - 1], fill=(220, 30, 30))
    draw.rectangle([width // 2, 0, width - 1, height - 1], fill=(30, 60, 220))
    exif = img.getexif()
    exif[274] = orientation
    exif[271] = "TestCameraCorp"
    exif[306] = "2026:12:15 20:00:00"
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif.tobytes(), quality=95)
    return buf.getvalue()


def make_heic_bytes(width: int = 64, height: int = 48, *, alpha: bool = False, orientation: int | None = None) -> bytes:
    """Create valid HEIC/HEIF image bytes via pillow-heif."""
    mode = "RGBA" if alpha else "RGB"
    img = Image.new(mode, (width, height), color=(0, 0, 0, 0) if alpha else (30, 120, 210))
    if alpha:
        draw = ImageDraw.Draw(img)
        draw.rectangle([8, 8, width - 9, height - 9], fill=(230, 90, 20, 255))
    exif = img.getexif()
    if orientation is not None:
        exif[274] = orientation
    exif[271] = "HeicTestCam"
    buf = io.BytesIO()
    img.save(buf, format="HEIF", exif=exif.tobytes())
    return buf.getvalue()


def make_bmp_bytes(width: int = 24, height: int = 24) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color=(100, 100, 100)).save(buf, format="BMP")
    return buf.getvalue()


def make_decompression_bomb_png_bytes(width: int = 25000, height: int = 25000) -> bytes:
    """Synthesize minimal PNG IHDR declaring huge dimensions to test decompression bomb guards."""
    sig = b"\x89PNG\r\n\x1a\n"
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    ihdr_crc = struct.pack(">I", zlib.crc32(b"IHDR" + ihdr_data) & 0xFFFFFFFF)
    ihdr = struct.pack(">I", len(ihdr_data)) + b"IHDR" + ihdr_data + ihdr_crc
    idat_data = zlib.compress(b"\x00" + b"\x00" * 3)
    idat_crc = struct.pack(">I", zlib.crc32(b"IDAT" + idat_data) & 0xFFFFFFFF)
    idat = struct.pack(">I", len(idat_data)) + b"IDAT" + idat_data + idat_crc
    iend_crc = struct.pack(">I", zlib.crc32(b"IEND") & 0xFFFFFFFF)
    iend = struct.pack(">I", 0) + b"IEND" + iend_crc
    return sig + ihdr + idat + iend


def make_zip_slip_bytes(dest_path: Path) -> Path:
    """Write a malicious ZIP archive containing path traversal entry."""
    with zipfile.ZipFile(dest_path, "w") as zf:
        zf.writestr("../../evil.txt", "traversal")
    return dest_path


def make_zip_bomb_like_bytes(dest_path: Path, uncompressed_bytes: int = 4 * 1024 * 1024) -> Path:
    """Write a highly compressed ZIP payload to test decompression ratio limits."""
    with zipfile.ZipFile(dest_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("zeros.bin", b"\x00" * uncompressed_bytes)
    return dest_path


def _synthesize_media_with_ffmpeg(filename: str, args: list[str]) -> bytes:
    ffmpeg_exe = discover_ffmpeg(Settings())
    if ffmpeg_exe is None:
        raise RuntimeError("FFmpeg is required to generate live media test fixtures.")
    tmpdir = Path(tempfile.mkdtemp(prefix="media_fixture_"))
    try:
        out_path = tmpdir / filename
        subprocess.run(
            [str(ffmpeg_exe), "-hide_banner", "-loglevel", "error", "-y", *args, str(out_path)],
            shell=False,
            check=True,
            capture_output=True,
        )
        return out_path.read_bytes()
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


@functools.lru_cache(maxsize=16)
def make_video_bytes(
    ext: str = "mp4",
    *,
    duration: float = 1.5,
    width: int = 160,
    height: int = 120,
    with_audio: bool = True,
    high_noise_bitrate: bool = False,
) -> bytes:
    """Generate a valid synthetic video file (mp4/mov/webm/mkv) via FFmpeg."""
    if high_noise_bitrate:
        input_args = [
            "-f",
            "lavfi",
            "-i",
            f"testsrc=duration={duration}:size={width}x{height}:rate=24,noise=alls=100:allf=t+u",
        ]
    else:
        input_args = ["-f", "lavfi", "-i", f"testsrc=duration={duration}:size={width}x{height}:rate=12"]

    if with_audio:
        input_args.extend(["-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}"])

    if ext == "webm":
        vcodec = ["-c:v", "libvpx-vp9", "-crf", "28", "-b:v", "0", "-deadline", "realtime", "-cpu-used", "4"]
        acodec = ["-c:a", "libopus", "-b:a", "96k"] if with_audio else ["-an"]
    else:
        crf = "10" if high_noise_bitrate else "23"
        vcodec = ["-c:v", "libx264", "-crf", crf, "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
        acodec = ["-c:a", "aac", "-b:a", "128k"] if with_audio else ["-an"]

    return _synthesize_media_with_ffmpeg(f"sample.{ext}", [*input_args, *vcodec, *acodec])


@functools.lru_cache(maxsize=16)
def make_audio_bytes(
    ext: str = "wav",
    *,
    duration: float = 1.5,
    bitrate_kbps: int = 192,
    sample_rate: int = 44100,
    channels: int = 2,
) -> bytes:
    """Generate valid synthetic WAV/MP3/M4A/AAC audio bytes via FFmpeg."""
    in_args = [
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=520:sample_rate={sample_rate}:duration={duration}",
        "-ac",
        str(channels),
    ]
    if ext == "wav":
        out_args = ["-c:a", "pcm_s16le"]
    elif ext == "mp3":
        out_args = ["-c:a", "libmp3lame", "-b:a", f"{bitrate_kbps}k"]
    elif ext in {"m4a", "aac"}:
        out_args = ["-c:a", "aac", "-b:a", f"{bitrate_kbps}k"]
    else:
        raise ValueError(f"Unsupported test fixture audio format: {ext}")
    return _synthesize_media_with_ffmpeg(f"sample.{ext}", [*in_args, *out_args])


def make_zero_duration_wav_bytes() -> bytes:
    """Synthesize a structurally valid RIFF/WAVE header containing 0 audio sample frames."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"")
    return buf.getvalue()


def make_unknown_codec_wav_bytes() -> bytes:
    """Synthesize a RIFF/WAVE file declaring unsupported format tag 0x9999."""
    fmt_chunk = b"fmt " + struct.pack("<IHHIIHH", 16, 0x9999, 1, 16000, 32000, 2, 16)
    data_chunk = b"data" + struct.pack("<I", 3200) + (b"\x00" * 3200)
    return b"RIFF" + struct.pack("<I", 4 + len(fmt_chunk) + len(data_chunk)) + b"WAVE" + fmt_chunk + data_chunk


def has_ffmpeg_and_ffprobe() -> bool:
    s = Settings()
    return discover_ffmpeg(s) is not None and discover_ffprobe(s) is not None
