"""Repository for anonymous session persistence and lookup."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.database.base import utcnow
from app.database.models.session import AnonymousSession


class SessionRepository:
    """Data-access layer for AnonymousSession records."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def create_session(self, token_hash: str, ttl_seconds: int) -> AnonymousSession:
        now = utcnow()
        record = AnonymousSession(
            token_hash=token_hash,
            owner_type="anonymous",
            is_active=True,
            created_at=now,
            last_seen_at=now,
            expires_at=now + timedelta(seconds=ttl_seconds),
        )
        self.db.add(record)
        self.db.commit()
        self.db.refresh(record)
        return record

    def get_active_by_token_hash(self, token_hash: str) -> AnonymousSession | None:
        now = utcnow()
        stmt = select(AnonymousSession).where(
            AnonymousSession.token_hash == token_hash,
            AnonymousSession.is_active.is_(True),
            AnonymousSession.expires_at > now,
        )
        record = self.db.scalar(stmt)
        if record is not None:
            record.last_seen_at = now
            self.db.commit()
        return record

    def get_by_id(self, session_id: str) -> AnonymousSession | None:
        return self.db.get(AnonymousSession, session_id)

    def deactivate_expired(self) -> int:
        now = utcnow()
        stmt = (
            update(AnonymousSession)
            .where(AnonymousSession.is_active.is_(True), AnonymousSession.expires_at <= now)
            .values(is_active=False)
        )
        result = self.db.execute(stmt)
        self.db.commit()
        return int(result.rowcount or 0)
