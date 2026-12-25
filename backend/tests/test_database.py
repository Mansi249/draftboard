"""Verify migrations and database constraints independently of API validation."""

import asyncio
from uuid import UUID, uuid4

import httpx2 as httpx
import pytest
from alembic import command
from fastapi import Depends, FastAPI
from sqlalchemy import delete, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import get_db
from main import app
from models import Annotation, Document


def test_migration_round_trip(test_engine, migrations):
    with test_engine.connect() as connection:
        assert connection.scalar(text("SELECT current_database()")) == test_engine.url.database
        assert test_engine.url.database.startswith("review_test_")
    tables = {"documents", "annotations", "document_series", "annotation_replies"}
    assert tables <= set(inspect(test_engine).get_table_names())
    command.downgrade(migrations, "base")
    assert tables.isdisjoint(inspect(test_engine).get_table_names())
    command.upgrade(migrations, "head")
    inspector = inspect(test_engine)
    assert tables <= set(inspector.get_table_names())
    for table, fields in [("documents", ["status", "created_at", "id"]),
                          ("annotations", ["document_id", "created_at", "id"])]:
        assert inspector.get_pk_constraint(table)["constrained_columns"] == ["id"]
        assert fields in [index["column_names"] for index in inspector.get_indexes(table)]
    command.check(migrations)


def test_upgrade_preserves_existing_image_and_annotation(test_engine, migrations):
    assert test_engine.url.database.startswith("review_test_")
    command.downgrade(migrations, "0001")
    with test_engine.begin() as db:
        doc = db.scalar(text("""
            INSERT INTO documents(original_filename, object_key, content_type, size_bytes, width, height, status)
            VALUES ('old.png', 'old', 'image/png', 12, 4, 3, 'ready') RETURNING id
        """))
        db.execute(text("""
            INSERT INTO annotations(document_id, x, y, width, height, comment)
            VALUES (:id, 0, 0, 1, 1, 'existing')
        """), {"id": doc})
    command.upgrade(migrations, "head")
    with Session(test_engine) as db:
        existing = db.get(Document, doc)
        assert (existing.series_id, existing.version_number, existing.object_key) == (doc, 1, "old")
        assert not existing.annotations[0].resolved and not existing.annotations[0].replies
        assert (existing.page_count, existing.thumbnail_status) == (1, "none")
        assert [(a.page, a.comment) for a in existing.annotations] == [(1, "existing")]
        db.delete(existing)
        db.commit()


def test_legacy_discussion_migration(test_engine, migrations):
    assert test_engine.url.database.startswith("review_test_")
    command.downgrade(migrations, "0003")
    uid, legacy = uuid4(), uuid4()
    with test_engine.begin() as db:
        db.execute(text("INSERT INTO document_series(id) VALUES (:id)"), {"id": uid})
        db.execute(text("""
            INSERT INTO documents(id,series_id,original_filename,object_key,content_type,size_bytes,width,height,status)
            VALUES (:id,:id,'old.png','old','image/png',12,4,3,'ready')
        """), {"id": uid})
        note = db.scalar(text("""
            INSERT INTO annotations(document_id,x,y,width,height,comment,resolved)
            VALUES (:id,0,0,1,1,'old',true) RETURNING id
        """), {"id": uid})
        db.execute(text("""
            INSERT INTO annotation_replies(annotation_id,reviewer_id,comment) VALUES (:id,:legacy,'legacy')
        """), {"id": note, "legacy": legacy})
    command.upgrade(migrations, "head")
    with Session(test_engine) as db, db.begin():
        doc = db.get(Document, uid)
        assert doc.series.owner_id is None
        item, = doc.annotations
        response, = item.replies
        assert item.resolved and item.author is None and not item.awaiting_review
        assert response.reviewer_id == legacy and response.author is None
        assert response.comment == "legacy"
        db.delete(response)
        db.flush()
        db.delete(doc)


def document(**changes):
    values = dict(original_filename="review.png", object_key="example/original.png",
                  content_type="image/png", size_bytes=512, width=800, height=600)
    return Document(**(values | changes))


def annotation(**changes):
    values = dict(x=0.25, y=0.5, width=0.75, height=0.5, comment="Edge")
    return Annotation(**(values | changes))


def test_defaults_relationship_and_database_cascade(session):
    doc = document()
    note = annotation()
    doc.annotations.append(note)
    session.add(doc)
    session.flush()
    assert doc.status == "pending"
    assert isinstance(doc.id, UUID) and isinstance(note.id, UUID)
    assert doc.created_at.tzinfo and note.created_at.tzinfo
    doc.status = "ready"
    session.flush()
    session.expire_all()
    assert note.document is doc and note.document_id == doc.id
    assert doc.status == "ready" and doc.annotations == [note]
    assert (note.x, note.y, note.width, note.height) == (0.25, 0.5, 0.75, 0.5)
    # Bulk DELETE bypasses ORM cascades and exercises the PostgreSQL foreign key.
    session.execute(delete(Document).where(Document.id == doc.id))
    assert session.scalar(select(Annotation.id)) is None


def rejected(session, instance, constraint):
    session.add(instance)
    with pytest.raises(IntegrityError) as failure:
        session.flush()
    assert failure.value.orig.diag.constraint_name == constraint


def test_duplicate_object_key(session):
    session.add(document())
    session.flush()
    rejected(session, document(), "uq_documents_object_key")


def test_full_image_and_maximum_comment(session):
    note = annotation(document=document(), x=0, y=0, width=1, height=1, comment="a" * 2000)
    session.add(note)
    session.flush()
    session.refresh(note)
    assert len(note.comment) == 2000


def test_missing_document(session):
    rejected(session, annotation(document_id=uuid4()), "fk_annotations_document")


@pytest.mark.parametrize(("changes", "constraint"), [
    ({"status": "unknown"}, "status"),
    ({"width": 0}, "dimensions"),
    ({"height": -1}, "dimensions"),
    ({"size_bytes": 0}, "size"),
])
def test_invalid_document(session, changes, constraint):
    rejected(session, document(**changes), "ck_documents_" + constraint)


@pytest.mark.parametrize(("changes", "constraint"), [
    ({"x": -0.1}, "origin"),
    ({"y": -0.1}, "origin"),
    ({"width": 0}, "dimensions"),
    ({"height": -0.1}, "dimensions"),
    ({"width": 0.76}, "bounds"),
    ({"height": 0.51}, "bounds"),
    ({"comment": ""}, "comment"),
    ({"comment": " \t\n "}, "comment"),
    ({"comment": "a" * 2001}, "comment"),
])
def test_invalid_annotation(session, changes, constraint):
    rejected(session, annotation(document=document(), **changes), "ck_annotations_" + constraint)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_nonfinite_coordinates(session, value):
    session.add(annotation(document=document(), x=value))
    with pytest.raises(IntegrityError) as failure:
        session.flush()
    assert failure.value.orig.sqlstate == "23514"  # PostgreSQL check violation


def test_request_sessions(test_engine):
    probe = FastAPI()
    seen = []

    @probe.get("/")
    def use_db(db: Session = Depends(get_db), same: Session = Depends(get_db)):
        assert db is same
        seen.append(db)
        db.add(document())
        db.flush()
        return db.scalar(text("SELECT current_database()"))

    async def requests():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=probe),
                                     base_url="http://test") as client:
            for _ in range(2):
                response = await client.get("/")
                assert response.json() == test_engine.url.database
                assert not seen[-1].in_transaction()

    asyncio.run(requests())
    assert seen[0] is not seen[1]
    with Session(test_engine) as session:
        assert session.scalar(select(Document.id)) is None


def test_health():
    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as client:
            response = await client.get("/health")
            assert response.status_code == 200
            assert response.json() == {"status": "ok"}

    asyncio.run(check())
