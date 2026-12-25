"""Check thread isolation, concurrent edits and the notifications emitted after committed changes."""

import asyncio
import json
from datetime import datetime, timezone
from uuid import UUID, uuid4

import httpx2 as httpx
import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import live
from main import app
from models import Annotation, Document, DocumentSeries

pytestmark = pytest.mark.anyio
RECT = {"x": 0.25, "y": 0.125, "width": 0.75, "height": 0.5, "comment": "Align text"}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def client(test_engine, owner):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test", headers=owner[1]) as api:
        yield api


@pytest.fixture
def documents(test_engine, owner):
    # Only metadata is needed for annotations. Never touch the storage bucket.
    assert test_engine.url.database.startswith("review_test_")
    ids = [uuid4(), uuid4(), uuid4()]
    with Session(test_engine) as db:
        for doc_id, status in zip(ids, ["ready", "ready", "pending"]):
            db.add(Document(id=doc_id, series=DocumentSeries(id=doc_id, owner_id=owner[0]), status=status, original_filename="mock.png",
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


async def test_create_list_and_delete(client, documents, session, owner):
    url = path(documents[0])
    assert (await client.get(url)).json() == []
    response = await client.post(url, json=RECT | {"comment": " \tAlign text\n"})
    assert response.status_code == 201
    saved = response.json()
    note_id = UUID(saved["id"])
    assert datetime.fromisoformat(saved["created_at"]).tzinfo is not None
    assert saved == RECT | {"page": 1, "id": str(note_id), "document_id": str(documents[0]),
                            "created_at": saved["created_at"], "resolved": False, "replies": [],
                            "awaiting_review": False, "author": {"id": str(owner[0]), "name": "Tester"}}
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

    monkeypatch.setattr(live, "publish", lambda *_: pytest.fail("Publication before commit"))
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


async def test_events_follow_commits(client, documents, test_engine, monkeypatch):
    doc_id = documents[0]
    observed = []

    async def capture(key, event, page):
        assert page == 1
        # Visibility from a second transaction proves commit preceded publication.
        with Session(test_engine) as db:
            exists = db.scalar(select(Annotation.id).where(Annotation.document_id == key)) is not None
        observed.append((key, event, exists))

    monkeypatch.setattr(live, "publish", capture)
    url = path(doc_id)
    saved = (await client.post(url, json=RECT)).json()
    assert (await client.delete(f"{path(documents[1])}/{saved['id']}")).status_code == 404
    assert (await client.delete(f"{url}/{saved['id']}")).status_code == 204
    assert observed == [(doc_id, "annotation.created", True), (doc_id, "annotation.deleted", False)]


async def test_unavailable_redis_preserves_writes(client, documents, monkeypatch):
    def offline():
        raise ConnectionError("offline")

    monkeypatch.setattr(live, "redis_client", offline)
    url = path(documents[0])
    response = await client.post(url, json=RECT)
    assert response.status_code == 201
    saved = response.json()
    assert (await client.get(url)).json() == [saved]
    assert (await client.delete(f"{url}/{saved['id']}")).status_code == 204
    assert (await client.get(url)).json() == []


def test_socket_rejects_bad_origin_and_unavailable_documents(owner, documents):
    with TestClient(app, headers=owner[1]) as browser:
        for doc_id, origin in [(documents[0], "https://example.org"),
                               (documents[2], live.ORIGINS[0]), (uuid4(), live.ORIGINS[1])]:
            with pytest.raises(WebSocketDisconnect):
                with browser.websocket_connect(f"/documents/{doc_id}/live", headers={"origin": origin}):
                    pytest.fail("Unexpected subscription")


def test_subscription_is_document_scoped_and_read_only(owner, documents, test_engine):
    assert test_engine.url.database in live.channel(documents[0])
    assert live.channel(documents[0]) != live.channel(documents[1])
    url = f"/documents/{documents[0]}/live"
    with TestClient(app, headers=owner[1]) as browser:
        with browser.websocket_connect(url, headers={"origin": live.ORIGINS[1]}) as socket:
            assert socket.receive_json() == {"type": "ready", "document_id": str(documents[0])}
            socket.send_text("annotation.created")
            with pytest.raises(WebSocketDisconnect) as error:
                socket.receive_json()
            assert error.value.code == 1008


@pytest.mark.parametrize("message", [
    {"type": "cursor", "x": -0.01, "y": 0},
    {"type": "cursor", "x": 0, "y": 1.01},
    {"type": "cursor", "x": float("nan"), "y": 0},
    {"type": "cursor", "x": True, "y": 0},
    {"type": "cursor", "x": 0, "y": 1, "connection": "forged"},
    {"type": "heartbeat", "document_id": "other"},
    {"type": "join", "reviewer": "bad-id"},
    {"type": "annotation.deleted"},
])
def test_live_protocol_rejects_invalid_messages(message):
    with pytest.raises(ValueError):
        live.incoming.validate_json(json.dumps(message))


async def test_redis_field_expiry_keeps_other_tab(documents, test_engine, monkeypatch):
    topic = live.channel(documents[0])
    assert test_engine.url.database.startswith("review_test_")
    key = topic + ":presence"
    reviewer = str(uuid4())
    async with live.redis_client() as client:
        try:
            assert (live.HEARTBEAT, live.PRESENCE_TTL) == (10, 30)
            await live.renew(client, topic, "active", reviewer)
            assert (await client.httl(key, "active"))[0] in (29, 30)
            monkeypatch.setattr(live, "PRESENCE_TTL", 1)
            await live.renew(client, topic, "stale", reviewer)
            assert await client.hlen(key) == 2
            await asyncio.sleep(1.2)
            assert await client.hgetall(key) == {"active": reviewer}
        finally:
            await client.delete(key)


def test_live_cursor_rejects_nonexistent_page(owner, documents):
    url = f"/documents/{documents[0]}/live"
    with TestClient(app, headers=owner[1]) as browser:
        with browser.websocket_connect(url, headers={"origin": live.ORIGINS[1]}) as ws:
            assert ws.receive_json()["type"] == "ready"
            ws.send_json({"type": "join"})
            assert ws.receive_json()["type"] == "presence"
            ws.send_json({"type": "cursor", "page": 2, "x": 0.5, "y": 0.5})
            with pytest.raises(WebSocketDisconnect) as error:
                ws.receive_json()
            assert error.value.code == 1008


def test_live_heartbeat_and_protocol_order(owner, documents, monkeypatch):
    monkeypatch.setattr(live, "HEARTBEAT", 1)
    url = f"/documents/{documents[0]}/live"
    reviewer = str(uuid4())
    with TestClient(app, headers=owner[1]) as browser:
        with browser.websocket_connect(url, headers={"origin": live.ORIGINS[1]}) as ws:
            assert ws.receive_json()["type"] == "ready"
            ws.send_json({"type": "join"})
            joined = ws.receive_json()
            assert list(joined["members"].values()) == [str(owner[0])]
            assert UUID(next(iter(joined["members"]))).version == 4
            beat = ws.receive_json()
            assert beat["type"] == "heartbeat"
            assert beat["members"] == joined["members"]
            ws.send_json({"type": "heartbeat"})
            ws.send_json({"type": "join"})
            with pytest.raises(WebSocketDisconnect) as error:
                ws.receive_json()
            assert error.value.code == 1008
