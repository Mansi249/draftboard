"""Share a connection pool within a process and give each request its own ORM session."""

from collections.abc import Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from config import settings

# A container restart can leave dead connections in the pool. Pre-ping checks them
# at checkout. An interrupted transaction still needs explicit recovery.
engine = create_engine(settings.database_url, pool_pre_ping=True, hide_parameters=True)


def database_identity(session: Session) -> str:
    """Distinguish even a recreated database with the same name."""
    return session.execute(text("""
        SELECT system_identifier::text || '/' || oid::text
        FROM pg_control_system(), pg_database
        WHERE datname = current_database()
    """)).scalar_one()


def get_db() -> Iterator[Session]:
    """FastAPI dependency. Callers commit explicitly. Close rolls back pending work."""
    # FastAPI caches this dependency within a request, so the document lookup and
    # the route can share one transaction. Leaving the context releases its connection.
    with Session(engine) as session:
        yield session
