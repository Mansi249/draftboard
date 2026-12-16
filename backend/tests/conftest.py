from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import database


@pytest.fixture(scope="session")
def migrations():
    return Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))


@pytest.fixture(scope="session")
def test_engine(migrations):
    """Run all DDL against a database created exclusively for this test run."""
    name = f"review_test_{uuid4().hex}"
    url = database.engine.url
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    isolated = create_engine(url.set(database=name))
    with admin.connect() as connection:
        connection.exec_driver_sql(f'CREATE DATABASE "{name}"')
        try:
            # Both Alembic env.py and the FastAPI dependency use database.engine.
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(database, "engine", isolated)
                command.upgrade(migrations, "head")
                yield isolated
        finally:
            isolated.dispose()
            connection.exec_driver_sql(f'DROP DATABASE "{name}"')
    admin.dispose()


@pytest.fixture
def session(test_engine):
    with Session(test_engine) as session:
        yield session
