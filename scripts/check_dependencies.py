"""Inspect Python packages and optional external binaries (LibreOffice, FFmpeg)."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
BACKEND_DIR = ROOT_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

PYTHON_MODULES = (
    "fastapi",
    "uvicorn",
    "pydantic",
    "cryptography",
    "sqlalchemy",
    "alembic",
    "pymupdf",
    "pypdf",
    "pdf2docx",
    "docx",
    "pptx",
    "openpyxl",
    "PIL",
    "pillow_heif",
    "segno",
    "pytest",
)


def main() -> int:
    print(f"Python executable: {sys.executable}")
    print(f"Python version: {sys.version.split()[0]}")
    print("\n--- Python Packages ---")
    missing_py = []
    for mod in PYTHON_MODULES:
        try:
            importlib.import_module(mod)
            print(f"[OK]      {mod}")
        except Exception as exc:
            print(f"[MISSING] {mod} ({exc})")
            missing_py.append(mod)

    print("\n--- Engine Dependencies ---")
    from app.config import get_settings
    from app.engines.registry import create_default_registry

    registry = create_default_registry(get_settings())
    for dep_name, info in sorted(registry.get_dependency_statuses().items()):
        marker = "OK" if info.available else "MISSING"
        print(f"[{marker:7}] {dep_name:14} -> {info.details}")

    if missing_py:
        print("\nInstall missing Python packages with: uv pip install -r backend/requirements.txt")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
