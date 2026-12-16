from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from config import settings

engine = create_engine(settings.database_url, pool_pre_ping=True)


def get_db() -> Iterator[Session]:
    """FastAPI dependency. Callers commit explicitly. Close rolls back pending work."""
    with Session(engine) as session:
        yield session
