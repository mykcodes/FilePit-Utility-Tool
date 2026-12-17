"""LibreOffice headless executable discovery and safe Office-to-PDF conversion."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from app.config import Settings
from app.core.exceptions import (
    MissingDependencyError,
    ProcessingError,
    ProcessingTimeoutError,
)
from app.engines.documents.validation import validate_pdf_artifact

logger = logging.getLogger(__name__)

_COMMON_SOFFICE_LOCATIONS: tuple[Path, ...] = (
    Path(r"C:\Program Files\LibreOffice\program\soffice.com"),
    Path(r"C:\Program Files\LibreOffice\program\soffice.exe"),
    Path(r"C:\Program Files (x86)\LibreOffice\program\soffice.com"),
    Path(r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"),
    Path("/usr/bin/soffice"),
    Path("/usr/bin/libreoffice"),
    Path("/usr/local/bin/soffice"),
    Path("/Applications/LibreOffice.app/Contents/MacOS/soffice"),
)


def _discover_windows_registry_soffice() -> Path | None:
    """Check standard Windows Registry install paths for LibreOffice when not on PATH."""
    if sys.platform != "win32":
        return None
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return None

    registry_queries = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\LibreOffice\UNO\InstallPath", None),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\LibreOffice\UNO\InstallPath", None),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\soffice.exe", None),
    )
    for hive, subkey, val_name in registry_queries:
        try:
            with winreg.OpenKey(hive, subkey) as key:
                raw_val, _ = winreg.QueryValueEx(key, val_name)
                if not raw_val:
                    continue
                candidate = Path(str(raw_val))
                if candidate.is_file():
                    return candidate
                if candidate.is_dir():
                    for exe_name in ("soffice.com", "soffice.exe"):
                        nested = candidate / exe_name
                        if nested.is_file():
                            return nested
        except OSError:
            continue
    return None


class LibreOfficeConverter:
    """Safely invokes LibreOffice headless (soffice) without shell execution."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def discover_executable(self) -> Path | None:
        """Locate LibreOffice executable via explicit config, PATH, common paths, or Windows registry."""
        if self._settings.libreoffice_path:
            configured = Path(self._settings.libreoffice_path)
            if configured.is_file():
                return configured
            if configured.is_dir():
                for rel in ("soffice.com", "soffice.exe", "program/soffice.com", "program/soffice.exe"):
                    nested = configured / rel
                    if nested.is_file():
                        return nested
            return None

        for cmd in ("soffice.com", "soffice", "libreoffice"):
            found = shutil.which(cmd)
            if found:
                candidate = Path(found)
                if candidate.is_file():
                    return candidate

        for location in _COMMON_SOFFICE_LOCATIONS:
            if location.is_file():
                return location

        return _discover_windows_registry_soffice()

    def is_available(self) -> tuple[bool, str | None]:
        """Return (is_available, details_message)."""
        exe = self.discover_executable()
        if exe is not None:
            return True, f"LibreOffice executable discovered ({exe.name})."
        if self._settings.libreoffice_path:
            return (
                False,
                "LIBREOFFICE_PATH is configured, but no executable exists at that path.",
            )
        return (
            False,
            "LibreOffice headless (soffice) was not found on PATH or standard install paths.",
        )

    def build_command(
        self,
        *,
        executable: Path,
        profile_dir: Path,
        output_dir: Path,
        input_path: Path,
    ) -> list[str]:
        """Build argument list for subprocess without shell execution."""
        profile_uri = profile_dir.resolve().as_uri()
        return [
            str(executable),
            "--headless",
            "--norestore",
            "--nolockcheck",
            "--nodefault",
            f"-env:UserInstallation={profile_uri}",
            "--convert-to",
            "pdf",
            "--outdir",
            str(output_dir),
            str(input_path),
        ]

    def convert_to_pdf(
        self,
        *,
        input_path: Path,
        input_extension: str,
        workdir: Path,
        timeout_seconds: int | None = None,
        cancel_check: Callable[[], bool] = lambda: False,
    ) -> tuple[Path, dict[str, object]]:
        """Convert DOCX/PPTX/XLSX to PDF in an isolated workspace with timeout, cancellation, and validation."""
        executable = self.discover_executable()
        if executable is None:
            raise MissingDependencyError(
                "LibreOffice headless (soffice) is required for Office-to-PDF conversion "
                "but is not installed or configured on this server.",
                details={"missing_dependency": "libreoffice"},
            )

        timeout = timeout_seconds or self._settings.processing_timeout_seconds
        safe_token = f"d{uuid.uuid4().hex[:8]}"
        ext = input_extension.lstrip(".").lower()

        # On Windows, LibreOffice's internal profile/UNO paths can exceed MAX_PATH (260 chars)
        # when nested inside long storage directories (e.g. pytest tmp_path), causing 0xC0000409.
        # Use a short isolated temporary runtime directory when workdir path is deep.
        short_temp_ctx: tempfile.TemporaryDirectory[str] | None = None
        if sys.platform == "win32" and len(str(workdir.resolve())) > 100:
            short_temp_ctx = tempfile.TemporaryDirectory(prefix="lo_")
            run_root = Path(short_temp_ctx.name)
        else:
            run_root = workdir

        try:
            staged_dir = run_root / "i"
            out_dir = run_root / "o"
            profile_dir = run_root / "p"
            staged_dir.mkdir(parents=True, exist_ok=True)
            out_dir.mkdir(parents=True, exist_ok=True)
            profile_dir.mkdir(parents=True, exist_ok=True)

            # Stage using a collision-free internal filename while handling Unicode/spaces safely
            staged_input = staged_dir / f"{safe_token}.{ext}"
            shutil.copyfile(input_path, staged_input)

            cmd = self.build_command(
                executable=executable,
                profile_dir=profile_dir,
                output_dir=out_dir,
                input_path=staged_input,
            )

            env = os.environ.copy()
            env["HOME"] = str(profile_dir)

            try:
                proc = subprocess.Popen(
                    cmd,
                    shell=False,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    cwd=str(run_root),
                    env=env,
                )
            except OSError as exc:
                logger.error("Failed to invoke LibreOffice subprocess: %s", exc)
                raise ProcessingError("Unable to launch LibreOffice headless converter.") from exc

            deadline = time.monotonic() + timeout
            stdout_text = ""
            stderr_text = ""

            try:
                while True:
                    if cancel_check():
                        proc.terminate()
                        try:
                            proc.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait(timeout=3)
                        raise ProcessingError("Office-to-PDF conversion was cancelled by user request.")

                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        proc.terminate()
                        try:
                            proc.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait(timeout=3)
                        logger.warning("LibreOffice conversion timed out after %ss", timeout)
                        raise ProcessingTimeoutError(
                            f"Office-to-PDF conversion exceeded the {timeout}-second execution timeout."
                        )

                    try:
                        stdout_text, stderr_text = proc.communicate(timeout=min(0.25, remaining))
                        break
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=2)

            generated_pdf = out_dir / f"{safe_token}.pdf"
            if proc.returncode != 0 or not generated_pdf.is_file():
                stderr_snippet = (stderr_text or stdout_text or "").strip()[:300]
                logger.error(
                    "LibreOffice conversion failed rc=%s detail=%s",
                    proc.returncode,
                    stderr_snippet,
                )
                raise ProcessingError(
                    "LibreOffice could not convert this document to PDF.",
                    details={"exit_code": proc.returncode},
                )

            pdf_meta = validate_pdf_artifact(generated_pdf)
            # Copy validated PDF back into job's workdir before short_temp_ctx cleans up
            final_dir = workdir / "lo_output"
            final_dir.mkdir(parents=True, exist_ok=True)
            expected_pdf = final_dir / f"{safe_token}.pdf"
            if generated_pdf != expected_pdf:
                shutil.copyfile(generated_pdf, expected_pdf)
            return expected_pdf, pdf_meta
        finally:
            if short_temp_ctx is not None:
                short_temp_ctx.cleanup()
