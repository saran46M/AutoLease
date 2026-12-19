"""
SQLAlchemy 2.x database configuration for AutoLease.

Uses the DATABASE_URL environment variable (PostgreSQL in production/local dev,
isolated SQLite allowed for automated tests). Never hardcodes credentials.
"""

from __future__ import annotations

import os
from typing import Generator, Optional

from dotenv import load_dotenv
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

load_dotenv()


class Base(DeclarativeBase):
    """Declarative base for all AutoLease ORM models."""


def get_database_url() -> str:
    """Return configured DATABASE_URL from environment."""
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError(
            "DATABASE_URL environment variable is not set. "
            "Configure it in backend/.env (see backend/.env.example)."
        )
    return url


def _build_engine(database_url: str) -> Engine:
    """Create a SQLAlchemy engine with pooling tuned for PostgreSQL vs SQLite."""
    is_sqlite = database_url.startswith("sqlite")
    if is_sqlite:
        engine = create_engine(
            database_url,
            connect_args={"check_same_thread": False},
            future=True,
        )

        # Enforce foreign key constraints in SQLite for accurate relational testing
        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        return engine

    return create_engine(
        database_url,
        pool_pre_ping=True,
        pool_size=int(os.getenv("DB_POOL_SIZE", "5")),
        max_overflow=int(os.getenv("DB_MAX_OVERFLOW", "10")),
        future=True,
    )


_engine: Optional[Engine] = None
_session_factory: Optional[sessionmaker[Session]] = None
_configured_url: Optional[str] = None


def get_engine() -> Engine:
    """Lazily initialize and return the global SQLAlchemy engine."""
    global _engine, _session_factory, _configured_url
    url = get_database_url()
    if _engine is None or _configured_url != url:
        _engine = _build_engine(url)
        _session_factory = sessionmaker(
            bind=_engine,
            autocommit=False,
            autoflush=False,
            expire_on_commit=False,
            class_=Session,
        )
        _configured_url = url
    return _engine


def SessionLocal() -> Session:
    """Create a new database session bound to the configured engine."""
    if _session_factory is None or _configured_url != get_database_url():
        get_engine()
    assert _session_factory is not None
    return _session_factory()


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a scoped SQLAlchemy session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def reset_engine() -> None:
    """Dispose cached engine (useful when switching DATABASE_URL in tests)."""
    global _engine, _session_factory, _configured_url
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _session_factory = None
    _configured_url = None
