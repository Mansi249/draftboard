"""Exercise the session boundary and series grants through HTTP and live connections."""

import secrets
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.websockets import WebSocketDisconnect

import auth
from assign_ownership import assign
from main import app
from models import Document, DocumentSeries, User


ORIGIN = auth.ORIGINS[1]
RECT = dict(x=0, y=0, width=.2, height=.5, comment="Check")
START = {"Origin": ORIGIN, "X-Review-CSRF": "sign-in"}


def account(verified=True):
    client = TestClient(app, headers=START)
    body = dict(email=f"{uuid4()}@example.org", password=secrets.token_urlsafe())
    result = client.post("/auth/register", json=dict(name="Alex", **body))
    assert result.status_code == 201
    assert "httponly" in result.headers["set-cookie"].lower()
    assert "samesite=strict" in result.headers["set-cookie"].lower()
    client.headers["X-Review-CSRF"] = result.json()["csrf"]
    if verified:
        code = auth.issue_challenge(UUID(result.json()["id"]))
        assert client.post("/auth/verify-email", json={"code": code}).status_code == 200
    return client, body


def seed(engine, owner=None):
    assert engine.url.database.startswith("review_test_")
    with Session(engine) as db, db.begin():
        series = DocumentSeries(id=uuid4(), owner_id=owner, next_version=3)
        ids = [series.id, uuid4()]
        for n, uid in enumerate(ids, 1):
            db.add(Document(id=uid, series=series, version_number=n, original_filename="test.pdf",
                            object_key=f"test/{uid}", content_type="application/pdf", size_bytes=10,
                            page_count=2, width=80, height=90, status="ready"))
        return ["/documents/" + str(uid) for uid in ids]


def test_live_permission_queries(test_engine, selects):
    import live
    owner, _ = account()
    other, body = account()
    old, _ = seed(test_engine, UUID(owner.get("/auth/me").json()["id"]))
    assert owner.put(old + "/collaborators", json=dict(email=body["email"], role="viewer")).status_code == 204
    for client in (owner, other):
        selects.clear()
        assert live.ready_version(UUID(old.split("/")[-1]), client.cookies.get(auth.COOKIE))
        assert len(selects) == 1


def test_session_csrf_expiry_and_rate_limit(test_engine):
    client = TestClient(app)
    assert client.get("/documents").status_code == 401
    body = dict(email="test@example.org", password=secrets.token_urlsafe())
    assert client.post("/auth/login", json=body).status_code == 403
    client, body = account()
    with Session(test_engine) as db:
        assert db.scalar(select(User.password_hash).where(User.email == body["email"])).startswith("$argon2id$")
    for headers in [{"Origin": "https://untrusted.example"}, {"X-Review-CSRF": "bad"}]:
        assert client.post("/auth/logout", headers=headers).status_code == 403
    old = client.cookies.get(auth.COOKIE)
    assert client.post("/auth/logout").status_code == 204
    assert not auth.session_id(old)
    assert client.get("/auth/me").status_code == 401
    assert client.post("/auth/login", headers=START, json=body).status_code == 200
    sid = client.cookies.get(auth.COOKIE)
    assert sid != old
    assert auth.sessions.ttl(auth.key("session", sid)) > 0
    auth.sessions.expire(auth.key("session", sid), 0)
    assert client.get("/documents").status_code == 401
    for _ in range(6):
        assert client.post("/auth/login", headers=START, json=body | {"password": secrets.token_hex()}).status_code == 401
    assert client.post("/auth/login", headers=START, json=body).status_code == 429


def test_unowned_and_authorization(test_engine):
    old, latest = seed(test_engine)
    owner, body = account()
    peer, other = account()
    assert not owner.get("/documents").json()
    assert assign(body["email"], False) >= 1
    assert owner.get(old).status_code == 404
    assign(body["email"], True)
    assert assign(other["email"], True) == 0
    assert owner.get(latest).json()["role"] == "owner"
    for client in [peer, TestClient(app, headers=START)]:
        for path in (old, latest):
            for suffix in ("", "/versions", "/thumbnail-url", "/image-url", "/file-url", "/annotations", "/collaborators"):
                assert client.get(path + suffix).status_code in (401, 404)
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(old + "/live"):
                pytest.fail("unauthorized socket")


def test_roles_revocation_and_correction(test_engine):
    owner, _ = account()
    peer, other = account()
    reviewer, third = account()
    old, new = seed(test_engine, UUID(owner.get("/auth/me").json()["id"]))
    sharing = old + "/collaborators"
    notes = old + "/annotations"
    data = {"email": other["email"], "role": "viewer"}
    assert owner.put(sharing, json=data).status_code == 204
    assert owner.put(sharing, json=data | {"email": third["email"], "role": "reviewer"}).status_code == 204
    assert peer.get(new).status_code == 200
    assert peer.get(old + "/versions").json()[0]["role"] == "viewer"
    assert peer.put(sharing, json=data).status_code == 403
    assert peer.post(notes, json=RECT).status_code == 403
    note = reviewer.post(notes, json=RECT).json()
    thread = notes + "/" + note["id"]
    assert peer.post(thread + "/replies", json={"comment": "test"}).status_code == 403
    assert peer.patch(thread, json={"resolved": True}).status_code == 403
    assert peer.delete(thread).status_code == 403
    assert owner.put(sharing, json=data | {"role": "editor"}).status_code == 204
    assert peer.patch(thread, json={"resolved": True}).status_code == 403
    correction = dict(comment="Fixed", submit=True, reference_id=new.split("/")[-1], reference_page=2)
    for extra, status in [({"reviewer_id": str(uuid4())}, 422), ({"reference_id": str(uuid4())}, 404),
                          ({"reference_page": 3}, 422)]:
        assert peer.post(thread + "/replies", json=correction | extra).status_code == status
    for accept in [False, True]:
        result = peer.post(thread + "/replies", json=correction)
        assert result.json()["awaiting_review"]
        assert peer.post(thread + "/replies", json=correction).status_code == 409
        updated = reviewer.patch(thread, json={"resolved": accept}).json()
        assert not updated["awaiting_review"] and updated["resolved"] == accept
    assert len(owner.get(notes).json()[0]["replies"]) == 2
    with peer.websocket_connect(old + "/live") as socket:
        assert socket.receive_json()["type"] == "ready"
        uid = peer.get("/auth/me").json()["id"]
        assert owner.delete(sharing + "/" + uid).status_code == 204
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
        assert closed.value.code == 4403
    assert peer.get(new + "/file-url").status_code == 404
    with reviewer.websocket_connect(old + "/live") as socket:
        assert socket.receive_json()["type"] == "ready"
        assert reviewer.post("/auth/logout").status_code == 204
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
        assert closed.value.code == 4403


def test_verification_required_for_grants_and_assignment(test_engine):
    owner, _ = account()
    peer, body = account(False)
    uid = UUID(peer.get("/auth/me").json()["id"])
    old, _ = seed(test_engine, UUID(owner.get("/auth/me").json()["id"]))
    url = old + "/collaborators"
    grant = dict(email=body["email"], role="viewer")
    assert owner.put(url, json=grant).status_code == 404
    with pytest.raises(ValueError):
        assign(body["email"], True)
    verify = "/auth/verify-email"
    challenge = auth.issue_challenge(uid)
    assert owner.post(verify, json={"code": challenge}).status_code == 400
    auth.sessions.expire(auth.key("verify", str(uid)), 0)
    assert peer.post(verify, json={"code": challenge}).status_code == 400
    challenge = auth.issue_challenge(uid)
    assert peer.post(verify, json={"code": challenge}).json()["email_verified"]
    assert peer.post(verify, json={"code": challenge}).status_code == 400
    assert owner.put(url, json=grant).status_code == 204
    assert all(m["email"] is None for m in peer.get(url).json())


def test_auth_redis_outage_and_expired_live_session(test_engine, monkeypatch):
    from redis.exceptions import ConnectionError
    client, _ = account()
    old, _ = seed(test_engine, UUID(client.get("/auth/me").json()["id"]))
    with client.websocket_connect(old + "/live") as socket:
        assert socket.receive_json()["type"] == "ready"
        auth.sessions.expire(auth.key("session", client.cookies.get(auth.COOKIE)), 0)
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
        assert closed.value.code == 4403

    def unavailable(*args, **kwargs):
        raise ConnectionError("test-only private detail")

    caller, _ = account()
    with monkeypatch.context() as patch:
        patch.setattr(auth.sessions, "get", unavailable)
        for path in ["/auth/me", "/documents", old + "/file-url"]:
            response = caller.get(path)
            assert response.status_code == 503 and "private detail" not in response.text
        with pytest.raises(WebSocketDisconnect):
            with caller.websocket_connect(old + "/live"):
                pytest.fail("Session check must fail closed")
    assert caller.get("/auth/me").status_code == 200


def test_write_limits_cors_and_error_privacy(test_engine):
    user, _ = account()
    path = "/documents/" + str(uuid4()) + "/collaborators"
    for method in ("PUT", "PATCH", "POST"):
        assert user.request(method, path, content=b"x" * 65537).status_code == 413
    response = user.put(path, json={"email": "private-address", "role": "not-a-role"})
    assert response.status_code == 422 and "not-a-role" not in response.text
    headers = {"Access-Control-Request-Method": "PUT", "Access-Control-Request-Headers": "X-Review-CSRF"}
    assert user.options(path, headers=headers).headers["access-control-allow-credentials"] == "true"
    assert user.options(path, headers=headers | {"Origin": "https://untrusted.example"}).status_code == 400
