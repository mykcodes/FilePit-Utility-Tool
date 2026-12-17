"""Dynamic discovery and safe subprocess tree termination helpers for FFmpeg/FFprobe."""

from __future__ import annotations

import logging
import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

from app.config import Settings

logger = logging.getLogger(__name__)


def executable_names(base_name: str) -> tuple[str, ...]:
    if sys.platform == "win32":
        return (f"{base_name}.exe", base_name)
    return (base_name,)


def _clean_path_value(raw: str) -> Path:
    cleaned = os.path.expandvars(raw.strip().strip('"').strip("'"))
    return Path(cleaned).expanduser()


def _find_in_directory(directory: Path, names: tuple[str, ...]) -> Path | None:
    if not directory.is_dir():
        return None
    for candidate_dir in (directory, directory / "bin"):
        if not candidate_dir.is_dir():
            continue
        for exe_name in names:
            candidate = candidate_dir / exe_name
            if candidate.is_file():
                return candidate
    return None


def _iter_windows_registry_path_dirs() -> list[Path]:
    """Read User and System PATH entries from Windows Registry to catch updates in live shells."""
    if sys.platform != "win32":
        return []
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return []

    dirs: list[Path] = []
    seen: set[str] = set()
    queries = (
        (winreg.HKEY_CURRENT_USER, r"Environment"),
        (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
    )
    for hive, subkey in queries:
        try:
            with winreg.OpenKey(hive, subkey) as key:
                raw_path, _ = winreg.QueryValueEx(key, "Path")
        except OSError:
            continue
        if not isinstance(raw_path, str):
            continue
        for raw_entry in raw_path.split(os.pathsep):
            entry = raw_entry.strip().strip('"')
            if not entry:
                continue
            expanded = _clean_path_value(entry)
            key_norm = str(expanded).lower()
            if key_norm not in seen:
                seen.add(key_norm)
                dirs.append(expanded)
    return dirs


def _discover_windows_registry_app_path(exe_filename: str, names: tuple[str, ...]) -> Path | None:
    """Inspect Windows App Paths registry keys for direct executable registration."""
    if sys.platform != "win32":
        return None
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return None

    subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_filename}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey) as key:
                raw_val, _ = winreg.QueryValueEx(key, None)
        except OSError:
            continue
        if not raw_val:
            continue
        candidate = _clean_path_value(str(raw_val))
        if candidate.is_file():
            return candidate
        resolved = _find_in_directory(candidate, names)
        if resolved is not None:
            return resolved
    return None


def _common_binary_locations(base_name: str) -> tuple[Path, ...]:
    """Return standard OS package-manager and manual install locations without user-specific paths."""
    if sys.platform != "win32":
        return (
            Path("/usr/bin") / base_name,
            Path("/usr/local/bin") / base_name,
            Path("/opt/homebrew/bin") / base_name,
            Path("/snap/bin") / base_name,
        )

    exe = f"{base_name}.exe"
    candidates: list[Path] = [
        Path(rf"C:\ffmpeg\bin\{exe}"),
        Path(rf"C:\Program Files\ffmpeg\bin\{exe}"),
        Path(rf"C:\Program Files (x86)\ffmpeg\bin\{exe}"),
    ]

    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidates.append(Path(local_app_data) / "Microsoft" / "WinGet" / "Links" / exe)
        winget_packages = Path(local_app_data) / "Microsoft" / "WinGet" / "Packages"
        if winget_packages.is_dir():
            for prefix in ("Gyan.FFmpeg*", "BtbN.FFmpeg*"):
                candidates.extend(winget_packages.glob(f"{prefix}/*/bin/{exe}"))

    program_data = os.environ.get("ProgramData")
    if program_data:
        candidates.append(Path(program_data) / "chocolatey" / "bin" / exe)

    user_profile = os.environ.get("USERPROFILE")
    if user_profile:
        candidates.append(Path(user_profile) / "scoop" / "shims" / exe)

    return tuple(candidates)


def discover_executable(
    *,
    configured_path: str | None,
    base_name: str,
    common_locations: Iterable[Path] | None = None,
) -> Path | None:
    """Resolve an external binary via config override, PATH, Windows Registry, or standard locations."""
    names = executable_names(base_name)

    if configured_path:
        configured = _clean_path_value(configured_path)
        if configured.is_file():
            return configured
        return _find_in_directory(configured, names)

    for cmd in names:
        found = shutil.which(cmd)
        if found:
            candidate = Path(found)
            if candidate.is_file():
                return candidate

    for reg_dir in _iter_windows_registry_path_dirs():
        if not reg_dir.is_dir():
            continue
        for exe_name in names:
            candidate = reg_dir / exe_name
            if candidate.is_file():
                return candidate

    reg_app = _discover_windows_registry_app_path(names[0], names)
    if reg_app is not None:
        return reg_app

    locations = common_locations if common_locations is not None else _common_binary_locations(base_name)
    for location in locations:
        if location.is_file():
            return location

    return None


def discover_ffmpeg(settings: Settings) -> Path | None:
    """Locate ffmpeg via config override, PATH, Windows Registry, or common locations."""
    return discover_executable(
        configured_path=settings.ffmpeg_path,
        base_name="ffmpeg",
        common_locations=_common_binary_locations("ffmpeg"),
    )


def discover_ffprobe(settings: Settings) -> Path | None:
    """Locate ffprobe via config override, PATH, Windows Registry, common locations, or beside ffmpeg."""
    found = discover_executable(
        configured_path=settings.ffprobe_path,
        base_name="ffprobe",
        common_locations=_common_binary_locations("ffprobe"),
    )
    if found is not None or settings.ffprobe_path:
        return found

    ffmpeg_exe = discover_ffmpeg(settings)
    if ffmpeg_exe is not None:
        for name in executable_names("ffprobe"):
            sibling = ffmpeg_exe.parent / name
            if sibling.is_file():
                return sibling
    return None


def popen_subprocess_kwargs() -> dict[str, object]:
    """Return OS-safe process-group isolation flags for subprocess.Popen."""
    if sys.platform == "win32":
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return {"creationflags": flags}
    return {"start_new_session": True}


def terminate_process_tree(proc: subprocess.Popen[Any]) -> None:
    """Forcefully and reliably stop a subprocess and any child processes across Windows and POSIX."""
    if proc.poll() is not None:
        return

    try:
        if sys.platform == "win32":
            proc.terminate()
            try:
                proc.wait(timeout=1.5)
                return
            except subprocess.TimeoutExpired:
                pass
            # Kill entire Windows process tree without shell execution
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                shell=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except Exception:
                pass
        else:
            pgid = os.getpgid(proc.pid)
            os.killpg(pgid, signal.SIGTERM)
            try:
                proc.wait(timeout=1.5)
                return
            except subprocess.TimeoutExpired:
                pass
            os.killpg(pgid, signal.SIGKILL)
            proc.wait(timeout=2.0)
    except Exception as exc:
        logger.debug("Subprocess tree cleanup fallback triggered: %s", exc)
        try:
            proc.kill()
            proc.wait(timeout=1.0)
        except Exception:
            pass
