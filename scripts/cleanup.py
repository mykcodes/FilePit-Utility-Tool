"""Manually trigger an immediate expired-file, orphan-object, and stale-workdir cleanup cycle."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
BACKEND_DIR = ROOT_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def main() -> int:
    from app.config import get_settings
    from app.core.logging import configure_logging
    from app.database.session import create_db_engine, create_session_factory, init_database
    from app.services.cleanup_service import CleanupService
    from app.storage.factory import create_storage_backend

    settings = get_settings()
    configure_logging(level=settings.log_level, log_format="console")
    engine = create_db_engine(settings)
    init_database(engine)
    session_factory = create_session_factory(engine)
    storage = create_storage_backend(settings)

    report = CleanupService(
        settings=settings,
        session_factory=session_factory,
        storage=storage,
    ).run_cleanup()

    print(
        f"Cleanup completed: purged_files={report.purged_files}, "
        f"expired_jobs={report.expired_jobs}, "
        f"deactivated_sessions={report.deactivated_sessions}, "
        f"removed_orphans={report.removed_orphan_keys}, "
        f"removed_stale_workdirs={report.removed_stale_workdirs}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
