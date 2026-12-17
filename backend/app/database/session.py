"""Database engine, session factory, and schema initialization helpers."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.database.base import Base


def create_db_engine(settings: Settings) -> Engine:
    """Create configured SQLAlchemy Engine supporting SQLite (WAL) and PostgreSQL."""
    is_sqlite = settings.is_sqlite
    connect_args: dict[str, object] = {}

    if is_sqlite:
        # Ensure parent directory exists for file-backed SQLite
        prefix = "sqlite:///"
        if settings.database_url.startswith(prefix) and not settings.database_url.startswith("sqlite:///:memory:"):
            db_path = Path(settings.database_url[len(prefix) :])
            db_path.parent.mkdir(parents=True, exist_ok=True)
        connect_args = {
            "check_same_thread": False,
            "timeout": 30.0,
        }

    engine = create_engine(
        settings.database_url,
        echo=settings.database_echo,
        future=True,
        pool_pre_ping=True,
        connect_args=connect_args,
    )

    if is_sqlite:
        @event.listens_for(engine, "connect")
        def _configure_sqlite_pragma(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA synchronous=NORMAL;")
            cursor.execute("PRAGMA foreign_keys=ON;")
            cursor.execute("PRAGMA busy_timeout=5000;")
            cursor.close()

    return engine


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create thread-safe SQLAlchemy sessionmaker."""
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def init_database(engine: Engine) -> None:
    """Ensure all ORM tables exist (used in local dev/tests alongside Alembic migrations)."""
    # Import models so metadata is fully populated before create_all
    from app.database import models as _models  # noqa: F401

    Base.metadata.create_all(bind=engine)


def check_database_health(engine: Engine) -> bool:
    """Run lightweight query to confirm database connectivity."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def get_db_session(session_factory: sessionmaker[Session]) -> Generator[Session, None, None]:
    """Dependency generator yielding a managed SQLAlchemy session."""
    session = session_factory()
    try:
        yield session
    finally:
        session.close()
