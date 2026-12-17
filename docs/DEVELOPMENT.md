# Development Guide

## Prerequisites

- **Python 3.12+** (tested on Python 3.12.13)
- **`uv`** (or standard `python -m venv` + `pip`)
- **Required for Office-to-PDF (`docx_to_pdf`, `pptx_to_pdf`, `xlsx_to_pdf`)**: LibreOffice (`soffice`)
- **Required for HEIC/HEIF images (`heic_to_jpg`, `heic_to_png`, and shared image ops on HEIC inputs)**: `pillow-heif` (included in `backend/requirements.txt`)
- **Required for QR generation (`txt_to_qr`)**: `segno` (pure Python BSD-3, included in `backend/requirements.txt`)
- **Required for queued sensitive parameter encryption (`pdf_encrypt`, `pdf_decrypt`)**: `cryptography` (included in `backend/requirements.txt`)
- **Required for Media Engine (`video_*`, `audio_*`, `wav_to_mp3`, `mp3_to_wav`, `m4a_to_mp3`)**: FFmpeg (`ffmpeg`) & FFprobe (`ffprobe`)
- **Optional Pre-Ingestion Malware Scanner**: Set `MALWARE_SCANNER_BACKEND=clamav` or `command` in `backend/.env` (`disabled` by default for zero-daemon local dev)

## Environment Setup

From the repository root:

```powershell
# 1. Create Python 3.12 virtual environment
uv venv --python 3.12 backend\.venv

# 2. Install backend dependencies
uv pip install --python backend\.venv\Scripts\python.exe -r backend\requirements.txt

# 3. Copy .env template and initialize storage + database
backend\.venv\Scripts\python.exe scripts\setup.py

# 4. Verify dependencies and optional external tools
backend\.venv\Scripts\python.exe scripts\check_dependencies.py
```

## Installing LibreOffice on Windows

1. Open an **Administrator PowerShell** terminal and run:
   ```powershell
   winget install --id TheDocumentFoundation.LibreOffice --accept-source-agreements --accept-package-agreements
   ```
   *(Alternatively, download the official Windows x86_64 `.msi` installer from `https://www.libreoffice.org/download/download-libreoffice/`.)*
2. Verify executable discovery (`C:\Program Files\LibreOffice\program\soffice.com` / `soffice.exe`, `PATH`, or Windows Registry):
   ```powershell
   backend\.venv\Scripts\python.exe scripts\check_dependencies.py
   ```
   Look for `[OK     ] libreoffice    -> LibreOffice executable discovered (...)`.
3. If installed in a custom directory, set `LIBREOFFICE_PATH` in `backend/.env` and restart the API server and worker.

## FFmpeg & FFprobe Setup (Media Engine)

- Both `ffmpeg` and `ffprobe` are automatically discovered from `FFMPEG_PATH` / `FFPROBE_PATH` (file or directory), process `PATH`, Windows User/System Registry `Path` entries (`HKCU\Environment` / `HKLM\SYSTEM\CurrentControlSet\Control\Session Manager\Environment`), Windows `App Paths`, and common installation directories (`C:\ffmpeg\bin`, WinGet, Chocolatey, Scoop).
- Resource limits in `backend/.env` control media safety: `MAX_MEDIA_DURATION_SECONDS` (`600`), `MAX_MEDIA_DIMENSION` (`3840`), `MAX_VIDEO_BITRATE_KBPS` (`20000`), `MAX_AUDIO_BITRATE_KBPS` (`512`), `MAX_GIF_DURATION_SECONDS` (`30`), `MAX_MEDIA_MERGE_FILES` (`10`), and `MAX_VIDEO_EXTRACT_FRAMES` (`30`).
- **Licensing Note**: Verified builds such as `gyan.dev essentials 9.1` use `--enable-gpl --enable-version3` (**GPLv3+**). If deploying commercially with LGPL requirements, use an LGPL-compiled FFmpeg build (`--disable-gpl`, without `--enable-version3` or GPL-only codecs such as `libx264`/`libx265`) and evaluate codec patent licensing as needed. Also note that `PyMuPDF` is dual-licensed **AGPLv3 / Commercial**, while `segno` (`1.6.6`) is **BSD-3-Clause**.

## Running the Platform Locally

Run each component in its own terminal from the repository root (or `backend/`):

### Terminal 1 — FastAPI Backend
```powershell
cd backend
.\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000 --reload
```

### Terminal 2 — Dedicated Background Worker
```powershell
cd backend
.\.venv\Scripts\python.exe -m app.workers.worker
```

### Terminal 3 — Minimal Verification Frontend
```powershell
python -m http.server 3000 --directory frontend
```

Visit:
- Frontend test console: `http://localhost:3000`
- Swagger API docs: `http://127.0.0.1:8000/docs`
- Health endpoint: `http://127.0.0.1:8000/api/v1/health`

## Database Migrations (Alembic)

```powershell
cd backend
.\.venv\Scripts\alembic.exe upgrade head
```

## Testing

Run the full automated suite (unit, integration, and security tests):

```powershell
cd backend
.\.venv\Scripts\python.exe -m pytest -v -rs
```

Run individual suites:
```powershell
cd backend
.\.venv\Scripts\python.exe -m pytest tests/unit -v
.\.venv\Scripts\python.exe -m pytest tests/integration -v -rs
.\.venv\Scripts\python.exe -m pytest tests/security -v
```

*(Note: `test_office_to_pdf_missing_dependency_or_live_conversion`, `test_live_libreoffice_pptx_to_pdf_if_installed`, `test_live_libreoffice_xlsx_to_pdf_if_installed`, and `test_live_libreoffice_failed_conversion_cleans_temp_dirs` execute live LibreOffice conversions when `soffice` is installed, and explicitly skip or test `503 MISSING_DEPENDENCY` when LibreOffice is absent.)*

## Manual Cleanup Utility

Run an immediate expiration and orphan-storage sweep:
```powershell
backend\.venv\Scripts\python.exe scripts\cleanup.py
```
