# Operation Compatibility Matrix

**Audit Date:** 2026-12-16  
**Status:** Feature Freeze Baseline (Code Inspection Snapshot)  
**Verified Against:** `app/utils/mime.py` (`FORMAT_REGISTRY`), `app/services/file_detection.py`, `app/services/file_validation.py`, `app/services/capability_service.py`, `app/services/job_service.py`, and all registered `OperationSpec` declarations.

---

## 1. Format Support & Upload Validation Matrix (`FORMAT_REGISTRY`)

All **28** canonical format identifiers defined in `FORMAT_REGISTRY`:

| Format ID | Category | Allowed Extensions | Canonical MIME | Upload Ingestion Behavior | `is_supported` | Active Ops Count | Planned Ops Count |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `pdf` | `document` | `.pdf` | `application/pdf` | Inspected via PyMuPDF; must have `>=1` page unless encrypted | `True` | **18** (`1` if encrypted; `17` if unencrypted) | **3** (`ai_*`) |
| `docx` | `document` | `.docx` | `application/vnd.openxmlformats-...wordprocessingml.document` | Zip-safety checked + opened with `python-docx` | `True` | **4** | **2** (`ai_summarize_document`, `ai_natural_language_command`) |
| `pptx` | `document` | `.pptx` | `application/vnd.openxmlformats-...presentationml.presentation` | Zip-safety checked + opened with `python-pptx` | `True` | **4** | **0** |
| `xlsx` | `document` | `.xlsx` | `application/vnd.openxmlformats-...spreadsheetml.sheet` | Zip-safety checked + opened with `openpyxl` | `True` | **4** | **1** (`ai_natural_language_command`) |
| `csv` | `document` | `.csv` | `text/csv` | Streaming UTF-8/16/CP1252 + `csv.reader` | `True` | **3** | **1** (`ai_natural_language_command`) |
| `txt` | `document` | `.txt` | `text/plain` | Streaming UTF-8/16/CP1252 decode | `True` | **4** | **1** (`ai_summarize_document`) |
| `html` | `document` | `.html`, `.htm` | `text/html` | Streaming UTF-8/16/CP1252 decode | `True` | **2** | **0** |
| `json` | `document` | `.json` | `application/json` | Encoding decode + strict `json.load()` syntax validation | `True` | **3** | **0** |
| `zip` | `archive` | `.zip` | `application/zip` | ZipSlip/ZipBomb check (`allow_encrypted=False`) | `True` | **1** (`zip_inspect`) | **0** |
| `jpg` | `image` | `.jpg`, `.jpeg` | `image/jpeg` | Pillow `verify()` + `MAX_IMAGE_PIXELS`/`MAX_IMAGE_DIMENSION` | `True` | **14** | **3** (`image_*` + `ai_ocr_enhance`) |
| `png` | `image` | `.png` | `image/png` | Pillow `verify()` + `MAX_IMAGE_PIXELS`/`MAX_IMAGE_DIMENSION` | `True` | **14** | **3** (`image_*` + `ai_ocr_enhance`) |
| `webp` | `image` | `.webp` | `image/webp` | Pillow `verify()` + `MAX_IMAGE_PIXELS`/`MAX_IMAGE_DIMENSION` | `True` | **14** | **2** (`image_remove_background`, `image_upscale`) |
| `heic` | `image` | `.heic`, `.heif` | `image/heic` | Supported when `pillow-heif` is loaded; rejects AVIF (`ftyp mif1` without `heic`/`heix`) | `True` (if `pillow-heif`) | **13** | **0** |
| `tiff` | `image` | `.tif`, `.tiff` | `image/tiff` | Pillow `verify()` + `MAX_IMAGE_PIXELS`/`MAX_IMAGE_DIMENSION` | `True` | **13** | **0** |
| `mp3` | `audio` | `.mp3` | `audio/mpeg` | FFprobe stream/duration/codec/no-video check | `True` (if FFmpeg) | **8** | **0** |
| `wav` | `audio` | `.wav` | `audio/wav` | FFprobe stream/duration/codec/no-video check | `True` (if FFmpeg) | **7** | **0** |
| `aac` | `audio` | `.aac`, `.m4a` | `audio/aac` | FFprobe check + M4A/MP4 container subtype detection | `True` (if FFmpeg)* | **8** | **0** |
| `mp4` | `video` | `.mp4` | `video/mp4` | FFprobe duration `<=600s` & dimension `<=3840px` check | `True` (if FFmpeg) | **13** (`12` if silent) | **0** |
| `mov` | `video` | `.mov` | `video/quicktime` | FFprobe duration & dimension check | `True` (if FFmpeg) | **13** (`12` if silent) | **0** |
| `mkv` | `video` | `.mkv` | `video/x-matroska` | FFprobe duration & dimension check | `True` (if FFmpeg) | **12** (`11` if silent) | **0** |
| `webm` | `video` | `.webm` | `video/webm` | FFprobe duration & dimension check | `True` (if FFmpeg) | **12** (`11` if silent) | **0** |
| `doc` | `document` | `.doc` | `application/msword` | Accepted OLE2 upload, processing disabled | **`False`** | **0** | **0** |
| `ppt` | `document` | `.ppt` | `application/vnd.ms-powerpoint` | Accepted OLE2 upload, processing disabled | **`False`** | **0** | **0** |
| `xls` | `document` | `.xls` | `application/vnd.ms-excel` | Accepted OLE2 upload, processing disabled | **`False`** | **0** | **0** |
| `rtf` | `document` | `.rtf` | `application/rtf` | Accepted `{\rtf` upload, processing disabled | **`False`** | **0** | **0** |
| `gif` | `image` | `.gif` | `image/gif` | Accepted GIF upload, processing disabled | **`False`** | **0** | **0** |
| `bmp` | `image` | `.bmp` | `image/bmp` | Accepted BMP upload, processing disabled | **`False`** | **0** | **0** |
| `svg` | `image` | `.svg` | `image/svg+xml` | **Explicitly rejected (`400 UNSUPPORTED_FORMAT`)** on upload | N/A | **0** | **0** |

*\*Note: If FFprobe is unavailable on the host, `.m4a` files with ISO BMFF `isom`/`mp42` major brand fall back to `mp4` and fail validation with `EXTENSION_MISMATCH` before reaching the FFmpeg-missing handler.*

---

## 2. Input-Format to Active-Operation Matrix

### 2.1 Document, Spreadsheet, Data, Text & Archive Formats

| Uploaded Format | Available Active Operations (`GET /api/v1/files/{id}/capabilities`) | Runtime Output Format(s) |
| --- | --- | --- |
| **`pdf` (unencrypted)** | `pdf_to_docx`, `pdf_to_txt`, `pdf_to_png`, `pdf_to_jpg`, `pdf_merge`, `pdf_split`, `pdf_extract_pages`, `pdf_reorder_pages`, `pdf_rotate`, `pdf_page_numbers`, `pdf_watermark`, `pdf_extract_images`, `pdf_to_html`, `pdf_compress`, `pdf_encrypt`, `pdf_metadata`, `files_to_zip` | `docx`, `txt`, `png`/`zip`, `jpg`/`zip`, `pdf`, `pdf`/`zip`, `png`/`jpg`/`zip`, `html`, `json`, `zip` |
| **`pdf` (encrypted)** | **`pdf_decrypt` ONLY** (all other 16 PDF ops & `files_to_zip` moved to `unavailable_operations`) | `pdf` |
| **`docx`** | `docx_to_pdf` *(LibreOffice)*, `docx_to_txt`, `docx_metadata`, `files_to_zip` | `pdf`, `txt`, `json`, `zip` |
| **`pptx`** | `pptx_to_pdf` *(LibreOffice)*, `pptx_to_txt`, `pptx_metadata`, `files_to_zip` | `pdf`, `txt`, `json`, `zip` |
| **`xlsx`** | `xlsx_to_pdf` *(LibreOffice)*, `xlsx_to_csv`, `xlsx_metadata`, `files_to_zip` | `pdf`, `csv`/`zip`, `json`, `zip` |
| **`csv`** | `csv_to_xlsx`, `csv_to_json`, `files_to_zip` | `xlsx`, `json`, `zip` |
| **`txt`** | `txt_to_pdf`, `txt_cleanup`, `txt_to_qr`, `files_to_zip` | `pdf`, `txt`, `png`/`svg`, `zip` |
| **`html`** | `html_to_pdf`, `files_to_zip` | `pdf`, `zip` |
| **`json`** | `json_format`, `json_to_csv` *(array of dicts only at runtime)*, `files_to_zip` | `json`, `csv`, `zip` |
| **`zip`** | `zip_inspect` *(non-encrypted ZIPs only)* | `json` |
| **`doc`, `ppt`, `xls`, `rtf`** | None (`available_operations = []`, upload stored with `is_supported=False`) | — |

### 2.2 Image Formats

| Uploaded Format | Format-Specific Conversions | Shared Active Image Operations (`image_*` + Archive) | Output Formats |
| --- | --- | --- | --- |
| **`jpg`** | `jpg_to_png`, `jpg_to_webp` | `image_compress`, `image_resize`, `image_crop`, `image_rotate`, `image_flip`, `image_metadata`, `image_strip_exif`, `image_to_pdf`, `image_watermark`, `image_filter`, `images_to_gif`, `files_to_zip` | `png`, `webp`, `jpg`, `json`, `pdf`, `gif`, `zip` |
| **`png`** | `png_to_jpg`, `png_to_webp` | `image_compress`, `image_resize`, `image_crop`, `image_rotate`, `image_flip`, `image_metadata`, `image_strip_exif`, `image_to_pdf`, `image_watermark`, `image_filter`, `images_to_gif`, `files_to_zip` | `jpg`, `webp`, `png`, `json`, `pdf`, `gif`, `zip` |
| **`webp`** | `webp_to_png`, `webp_to_jpg` | `image_compress`, `image_resize`, `image_crop`, `image_rotate`, `image_flip`, `image_metadata`, `image_strip_exif`, `image_to_pdf`, `image_watermark`, `image_filter`, `images_to_gif`, `files_to_zip` | `png`, `jpg`, `webp`, `json`, `pdf`, `gif`, `zip` |
| **`heic`** *(if `pillow-heif`)* | `heic_to_jpg`, `heic_to_png` | `image_resize`, `image_crop`, `image_rotate`, `image_flip`, `image_metadata`, `image_strip_exif`, `image_to_pdf`, `image_watermark`, `image_filter`, `images_to_gif`, `files_to_zip` *(Note: `image_compress` excluded)* | `jpg`, `png`, `heic`, `json`, `pdf`, `gif`, `zip` |
| **`tiff`** | `tiff_to_png`, `tiff_to_jpg` | `image_resize`, `image_crop`, `image_rotate`, `image_flip`, `image_metadata`, `image_strip_exif`, `image_to_pdf`, `image_watermark`, `image_filter`, `images_to_gif`, `files_to_zip` *(Note: `image_compress` excluded)* | `png`, `jpg`, `tiff`, `json`, `pdf`, `gif`, `zip` |
| **`gif`, `bmp`** | None (`available_operations = []`, `is_supported=False`) | None | — |
| **`svg`** | Blocked at upload (`400 UNSUPPORTED_FORMAT`) | None | — |

### 2.3 Video & Audio Formats (FFmpeg + FFprobe Required)

| Uploaded Format | Container-Specific Conversions | Shared Active Media Operations (+ `files_to_zip`) | Conditional Exclusions |
| --- | --- | --- | --- |
| **`mp4`** | `mp4_to_webm` | `video_compress`, `video_trim`, `video_to_mp3`, `video_thumbnail`, `video_metadata`, `video_to_gif`, `video_mute`, `video_resize`, `video_watermark`, `video_merge`, `video_extract_frames`, `files_to_zip` | `video_to_mp3` removed when `has_audio=False` (`video_mute` still shown) |
| **`mov`** | `mov_to_mp4` | `video_compress`, `video_trim`, `video_to_mp3`, `video_thumbnail`, `video_metadata`, `video_to_gif`, `video_mute`, `video_resize`, `video_watermark`, `video_merge`, `video_extract_frames`, `files_to_zip` | `video_to_mp3` removed when `has_audio=False` |
| **`mkv`, `webm`** | None *(neither `mkv_to_mp4` nor `webm_to_mp4` exists; can convert via `video_merge`)* | `video_compress`, `video_trim`, `video_to_mp3`, `video_thumbnail`, `video_metadata`, `video_to_gif`, `video_mute`, `video_resize`, `video_watermark`, `video_merge`, `video_extract_frames`, `files_to_zip` | `video_to_mp3` removed when `has_audio=False` |
| **`mp3`** | `mp3_to_wav` | `audio_compress`, `audio_metadata`, `audio_trim`, `audio_merge`, `audio_volume`, `audio_speed`, `files_to_zip` | — |
| **`wav`** | `wav_to_mp3` | `audio_metadata`, `audio_trim`, `audio_merge`, `audio_volume`, `audio_speed`, `files_to_zip` *(`audio_compress` intentionally excluded)* | — |
| **`aac` (`.aac` & `.m4a`)** | `m4a_to_mp3` | `audio_compress`, `audio_metadata`, `audio_trim`, `audio_merge`, `audio_volume`, `audio_speed`, `files_to_zip` | Preserves `.m4a` container/filename cleanly when input was M4A |

---

## 3. Multi-Input Operations Compatibility (`supports_multiple_inputs=True`)

`JobService._prepare_job_spec` validates every `additional_file_ids` item for session ownership, active non-expired state, `is_supported=True`, unencrypted PDF check, and `extra_file.detected_format in spec.input_formats`.

| Operation ID | Minimum Total Files | Maximum Total Files | Homogeneous Only? | Cross-Format Mixing Supported? | Runtime Behavior on 1 File |
| --- | --- | --- | --- | --- | --- |
| `pdf_merge` | 2 | `max_merge_files` (20) | Yes (`pdf` only) | N/A | Rejected (`422 INVALID_PARAMETERS`) |
| `images_to_gif` | 2 | 50 (hardcoded in engine) | No | **Yes** (any mix of `jpg`, `png`, `webp`, `heic`, `tiff`) | Rejected (`422 INVALID_PARAMETERS`) |
| `video_merge` | 2 | `max_media_merge_files` (10) | No | **Yes** (any mix of `mp4`, `mov`, `mkv`, `webm`, mixed audio/silent clips -> `mp4`) | Rejected (`422 INVALID_PARAMETERS`) |
| `audio_merge` | 2 | `max_media_merge_files` (10) | No | **Yes** (any mix of `mp3`, `wav`, `aac`/`.m4a` -> `mp3` or `wav`) | Rejected (`422 INVALID_PARAMETERS`) |
| `files_to_zip` | **1** (`additional_file_ids` optional) | `max_merge_files` (20) | No | **Yes** (any mix of 20 supported formats) | Succeeds (archives single file) |

---

## 4. Dynamic Output Format Resolution & Exceptions

| Behavior Category | Operations Affected | Spec `output_format` | Queued `job.output_format` | Final Completed `output_format` |
| --- | --- | --- | --- | --- |
| Fixed output | `docx_to_pdf`, `pdf_merge`, `video_to_gif`, `mp4_to_webm`, etc. | Fixed | Fixed | Fixed |
| Format-preserving (`same_as_input`) | `image_compress`, `image_resize`, `video_compress`, `video_mute`, `audio_trim`, `audio_volume`, etc. | `same_as_input` | `primary_file.detected_format` | `primary_file.detected_format` *(Note: `.m4a` stores `aac` while filename is `.m4a`)* |
| Pre-execution param switch | `video_thumbnail`, `audio_merge`, `txt_to_qr` | Default (`jpg`/`mp3`/`png`) | Resolved from `parameters["output_format"]` before queue | Matches chosen format |
| Multi-output escalation to ZIP | `pdf_to_png`, `pdf_to_jpg`, `pdf_split`, `xlsx_to_csv` | Single format (`png`/`jpg`/`pdf`/`csv`) | Single format | Single format **OR** `zip` if >1 item/range/sheet |
| Single-output unwrap from ZIP | `pdf_extract_images` | `zip` | `zip` | `zip` if >=2 images, **OR `png`/`jpg`** if 1 image extracted |
