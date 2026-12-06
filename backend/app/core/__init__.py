"""Core configuration and dependencies for Job Readiness Journey (F3)."""

from contextlib import contextmanager
from typing import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from backend.app.config import get_settings


_engine = None
_session_factory = None


def get_engine():
    """Get or create the SQLAlchemy engine."""
    global _engine
    if _engine is None:
        settings = get_settings()
        _engine = create_engine(settings.database_url, pool_pre_ping=True)
    return _engine


def get_session_factory():
    """Get or create the session factory."""
    global _session_factory
    if _session_factory is None:
        _session_factory = sessionmaker(bind=get_engine(), expire_on_commit=False)
    return _session_factory


@contextmanager
def get_db() -> Generator[Session, None, None]:
    """Dependency for FastAPI to get a database session."""
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def init_db() -> None:
    """Initialize database (create tables if they don't exist)."""
    from db.schema_v1 import metadata
    metadata.create_all(get_engine())


def drop_db() -> None:
    """Drop all tables (use with caution)."""
    from db.schema_v1 import metadata
    metadata.drop_all(get_engine())
