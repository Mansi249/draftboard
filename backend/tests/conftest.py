"""Provide isolated infrastructure and scoped instrumentation for backend integration tests."""

from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import database


@pytest.fixture
def selects(test_engine):
    """Count executed reads including lazy ORM loads, then detach the listener before the next test."""
    from sqlalchemy import event
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(test_engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(test_engine, "before_cursor_execute", record)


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


@pytest.fixture
def owner(test_engine):
    import auth
    from sqlalchemy import delete, update
    from models import User, DocumentSeries

    assert test_engine.url.database.startswith("review_test_")
    uid, token = uuid4(), uuid4().hex
    with test_engine.begin() as conn:
        conn.execute(User.__table__.insert().values(id=uid, email=f"{uid}@test.example",
                                                    name="Tester", password_hash="disabled"))
    session_key = auth.key("session", token)
    auth.sessions.set(session_key, str(uid), ex=300)
    try:
        yield uid, {"Origin": auth.ORIGINS[1], "Cookie": f"{auth.COOKIE}={token}",
                    "X-Review-CSRF": auth.csrf(token)}
    finally:
        auth.sessions.delete(session_key)
        with test_engine.begin() as conn:
            conn.execute(update(DocumentSeries).where(DocumentSeries.owner_id == uid).values(owner_id=None))
            conn.execute(delete(User).where(User.id == uid))
