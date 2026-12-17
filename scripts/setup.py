"""Initialize local .env, storage folders, and Alembic-managed database schema."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
BACKEND_DIR = ROOT_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def main() -> int:
    env_example = BACKEND_DIR / ".env.example"
    env_target = BACKEND_DIR / ".env"
    if not env_target.exists() and env_example.exists():
        import secrets as _secrets

        template = env_example.read_text(encoding="utf-8")
        lines = []
        for line in template.splitlines():
            if line.strip() == "SESSION_SECRET_KEY=":
                lines.append(f"SESSION_SECRET_KEY={_secrets.token_urlsafe(48)}")
            elif line.strip() == "JOB_SECRET_ENCRYPTION_KEY=":
                lines.append(f"JOB_SECRET_ENCRYPTION_KEY={_secrets.token_urlsafe(48)}")
            else:
                lines.append(line)
        env_target.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"Created {env_target} from .env.example with freshly generated local secrets")
    else:
        print(f"Environment file already present: {env_target}")

    from alembic import command
    from alembic.config import Config
    from app.config import get_settings
    from app.storage.factory import create_storage_backend

    settings = get_settings()
    storage = create_storage_backend(settings)
    storage_ok = storage.health_check()

    # Ensure parent directory exists for SQLite URL before running Alembic
    if settings.is_sqlite and settings.database_url.startswith("sqlite:///"):
        db_file = Path(settings.database_url[len("sqlite:///") :])
        db_file.parent.mkdir(parents=True, exist_ok=True)

    alembic_cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    command.upgrade(alembic_cfg, "head")

    print(f"Database migrated (head) at: {settings.database_url}")
    print(f"Storage directory ready at: {settings.storage_dir} (healthy={storage_ok})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
