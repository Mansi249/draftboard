import json
from datetime import datetime, timezone
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from main import app
from models import Annotation, Document

pytestmark = pytest.mark.anyio
RECT = {"x": 0.25, "y": 0.125, "width": 0.75, "height": 0.5, "comment": "Align text"}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def client(test_engine):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as api:
        yield api


@pytest.fixture
def documents(test_engine):
    # Only metadata is needed for annotations. Never touch the storage bucket.
    assert test_engine.url.database.startswith("review_test_")
    ids = [uuid4(), uuid4(), uuid4()]
    with Session(test_engine) as db:
        for doc_id, status in zip(ids, ["ready", "ready", "pending"]):
            db.add(Document(id=doc_id, status=status, original_filename="mock.png",
                            object_key=f"test/{doc_id}", content_type="image/png",
                            width=800, height=600, size_bytes=500))
        db.commit()
    try:
        yield ids
    finally:
        with test_engine.begin() as conn:
            conn.execute(delete(Document).where(Document.id.in_(ids)))


def path(doc_id):
    return f"/documents/{doc_id}/annotations"


async def test_create_list_and_delete(client, documents, session):
    url = path(documents[0])
    assert (await client.get(url)).json() == []
    response = await client.post(url, json=RECT | {"comment": " \tAlign text\n"})
    assert response.status_code == 201
    saved = response.json()
    note_id = UUID(saved["id"])
    assert datetime.fromisoformat(saved["created_at"]).tzinfo is not None
    assert saved == RECT | {"id": str(note_id), "document_id": str(documents[0]),
                            "created_at": saved["created_at"]}
    assert session.scalar(select(Annotation.id)) == note_id
    assert (await client.get(url)).json() == [saved]

    deleted = await client.delete(f"{url}/{note_id}")
    assert deleted.status_code == 204 and not deleted.content
    assert (await client.get(url)).json() == []
    assert session.scalar(select(Annotation.id)) is None
    assert (await client.delete(f"{url}/{note_id}")).status_code == 404


async def test_cross_document_access(client, documents):
    a, b = map(path, documents[:2])
    first = (await client.post(a, json=RECT)).json()
    second = (await client.post(b, json=RECT | {"comment": "Separate"})).json()
    wrong = await client.delete(f"{b}/{first['id']}")
    missing = await client.delete(f"{b}/{uuid4()}")
    assert wrong.status_code == missing.status_code == 404
    assert wrong.json() == missing.json()
    assert (await client.get(a)).json() == [first]
    assert (await client.get(b)).json() == [second]


async def test_unavailable_documents(client, documents, session):
    for doc_id in [documents[2], uuid4()]:
        url = path(doc_id)
        assert (await client.post(url, json=RECT)).status_code == 404
        assert (await client.get(url)).status_code == 404
        assert (await client.delete(f"{url}/{uuid4()}")).status_code == 404
    assert session.scalar(select(Annotation.id)) is None


async def test_order_uses_timestamp_then_uuid(client, documents, session):
    created = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for number, day in [(3, 1), (1, 2), (2, 1)]:
        session.add(Annotation(id=UUID(int=number), created_at=created.replace(day=day),
                               document_id=documents[0], **RECT))
    session.commit()
    for _ in range(2):
        rows = (await client.get(path(documents[0]))).json()
        assert [UUID(row["id"]).int for row in rows] == [2, 3, 1]


@pytest.mark.parametrize("invalid", [
    {"x": -0.001}, {"x": 1}, {"y": -0.01}, {"y": 1},
    {"width": 0}, {"height": 0}, {"width": -0.1}, {"height": -0.1},
    {"width": 1.1}, {"height": 1.1},
    {"width": 0.750000001}, {"height": 0.875000001},
    {"x": True}, {"width": "0.25"}, {"y": None},
    {"comment": ""}, {"comment": " \t\n "}, {"comment": "a" * 2001},
    {"comment": "a\x00b"}, {"document_id": str(uuid4())},
])
async def test_invalid_fields(client, documents, invalid, session):
    response = await client.post(path(documents[0]), json=RECT | invalid)
    assert response.status_code == 422
    assert session.scalar(select(Annotation.id)) is None


@pytest.mark.parametrize(("field", "token"), [
    ("x", "NaN"), ("y", "Infinity"), ("width", "-Infinity"), ("height", "1e999"),
])
async def test_nonfinite_json_numbers(client, documents, field, token, session):
    # JSON encoders normally refuse nonfinite numbers. Send the actual wire data.
    raw = json.dumps(RECT | {field: "TOKEN"}).replace('"TOKEN"', token)
    response = await client.post(path(documents[0]), content=raw,
                                 headers={"Content-Type": "application/json"})
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", field]
    assert session.scalar(select(Annotation.id)) is None


async def test_roundoff_is_corrected_before_commit(client, documents):
    url = path(documents[0])
    payload = RECT | {"width": 0.7500000000000002, "height": 0.8750000000000002}
    assert payload["x"] + payload["width"] > 1
    assert payload["y"] + payload["height"] > 1
    response = await client.post(url, json=payload)
    assert response.status_code == 201
    saved = response.json()
    assert saved["x"] + saved["width"] == saved["y"] + saved["height"] == 1
    assert (await client.get(url)).json() == [saved]


async def test_full_image_and_comment_limit(client, documents):
    payload = {"x": 0, "y": 0, "width": 1, "height": 1, "comment": "a" * 2000}
    response = await client.post(path(documents[0]), json=payload)
    assert response.status_code == 201
    assert response.json()["comment"] == payload["comment"]


async def test_write_failures_roll_back(client, documents, monkeypatch):
    url = path(documents[0])
    saved = (await client.post(url, json=RECT)).json()

    def fail_commit(self):
        raise SQLAlchemyError("private database details")

    monkeypatch.setattr(Session, "commit", fail_commit)
    for response in (await client.post(url, json=RECT), await client.delete(f"{url}/{saved['id']}")):
        assert response.status_code == 503
        assert "private database details" not in response.text
    assert (await client.get(url)).json() == [saved]


async def test_delete_preflight(client, documents):
    response = await client.options(f"{path(documents[0])}/{uuid4()}", headers={
        "Origin": "http://localhost:5173", "Access-Control-Request-Method": "DELETE",
    })
    assert response.status_code == 200
    assert "DELETE" in response.headers["access-control-allow-methods"]
