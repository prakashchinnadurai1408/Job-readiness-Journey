"""Core configuration and dependencies for Job Readiness Journey (F3)."""

from typing import Generator

from sqlalchemy import create_engine, inspect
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
    """Require release migrations rather than silently creating a partial schema."""
    from db.schema_v8 import metadata

    existing = set(inspect(get_engine()).get_table_names())
    if not set(metadata.tables) <= existing:
        raise RuntimeError(
            "Database migration 0008 is required; run python -m alembic upgrade head before starting"
        )


def drop_db() -> None:
    """Drop all tables (use with caution)."""
    from db.schema_v1 import metadata

    metadata.drop_all(get_engine())
