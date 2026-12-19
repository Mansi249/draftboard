from collections.abc import Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from config import settings

engine = create_engine(settings.database_url, pool_pre_ping=True)


def database_identity(session: Session) -> str:
    """Distinguish even a recreated database with the same name."""
    return session.execute(text("""
        SELECT system_identifier::text || '/' || oid::text
        FROM pg_control_system(), pg_database
        WHERE datname = current_database()
    """)).scalar_one()


def get_db() -> Iterator[Session]:
    """FastAPI dependency. Callers commit explicitly. Close rolls back pending work."""
    with Session(engine) as session:
        yield session
