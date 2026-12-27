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
    assert result.status_code == 202
    assert "set-cookie" not in result.headers
    result = client.post("/auth/login", json=body)
    assert result.status_code == 200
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
    for _ in range(7):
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


def test_registration_conflict_is_neutral_and_keeps_credentials(test_engine):
    client = TestClient(app, headers=START)
    body = dict(email=f"{uuid4()}@example.org", password=secrets.token_urlsafe())
    first = client.post("/auth/register", json=dict(name="Alex", **body))
    duplicate = dict(name="Someone", email=body["email"].upper(), password=secrets.token_urlsafe())
    second = client.post("/auth/register", json=duplicate)
    assert first.status_code == second.status_code == 202
    assert first.content == second.content
    assert all("set-cookie" not in response.headers for response in (first, second))
    assert client.get("/auth/me").status_code == 401
    assert client.post("/auth/login", json=body | {"password": duplicate["password"]}).status_code == 401
    result = client.post("/auth/login", json=body)
    assert result.json()["name"] == "Alex" and not result.json()["email_verified"]


def test_login_budgets_protect_returning_browser_and_other_networks(test_engine, monkeypatch):
    client, body = account()
    assert client.post("/auth/logout").status_code == 204
    stranger = TestClient(app, headers=START, client=("192.0.2.80", 50000))
    wrong = body | {"password": secrets.token_urlsafe()}
    # Untrusted headers must not split a single source into multiple budgets.
    for i in range(6):
        response = stranger.post("/auth/login", json=wrong, headers={"X-Real-IP": f"192.0.2.{i}"})
        assert response.status_code == (401 if i < 5 else 429)
    monkeypatch.setattr(auth.settings, "trusted_proxy_ip", "testclient")
    other = TestClient(app, headers=START | {"X-Real-IP": "192.0.2.10"})
    assert other.post("/auth/login", json=body).status_code == 200
    stranger = TestClient(app, headers=START)
    # First login + five wrong + another network's login leaves one attempt.
    for i in range(2):
        response = stranger.post("/auth/login", json=wrong, headers={"X-Real-IP": f"192.0.2.{20+i}"})
        assert response.status_code == (401 if i == 0 else 429)
    assert client.get("/auth/me").status_code == 401
    assert client.post("/auth/login", headers=START, json=body).status_code == 200


def test_usage_is_per_user_and_action_with_expiry(test_engine, monkeypatch):
    monkeypatch.setattr(auth.settings, "annotations_per_minute", 1)
    monkeypatch.setattr(auth.settings, "replies_per_minute", 1)
    for _ in range(2):
        client, _ = account()
        uid = UUID(client.get("/auth/me").json()["id"])
        old, _ = seed(test_engine, uid)
        url = old + "/annotations"
        note = client.post(url, json=RECT)
        assert note.status_code == 201
        blocked = client.post(url, json=RECT)
        assert blocked.status_code == 429 and 1 <= int(blocked.headers["retry-after"]) <= 60
        replies = url + "/" + note.json()["id"] + "/replies"
        assert client.post(replies, json={"comment": "OK"}).status_code == 201
        assert client.post(replies, json={"comment": "OK"}).status_code == 429
        counter = auth.key("annotations", str(uid))
        assert 0 < auth.sessions.ttl(counter) <= 60
        auth.sessions.expire(counter, 0)
        assert client.post(url, json=RECT).status_code == 201


def test_batched_checks_distinguish_sessions_and_missed_grant_changes(test_engine, selects, monkeypatch):
    import live
    from models import Grant
    owner, _ = account()
    peer, body = account()
    owner_id = UUID(owner.get("/auth/me").json()["id"])
    uid = UUID(peer.get("/auth/me").json()["id"])
    old, new = seed(test_engine, owner_id)
    assert owner.put(old + "/collaborators", json=dict(email=body["email"], role="viewer")).status_code == 204

    def check(client, path):
        token = client.cookies.get(auth.COOKIE)
        doc = UUID(path.split("/")[-1])
        return auth.key("session", token), doc, live.ready_version(doc, token)

    first, second = check(owner, old), check(peer, new)
    expired = (auth.key("session", uuid4().hex), *second[1:])
    reads = []
    mget = auth.sessions.mget

    def record(keys):
        reads.append(len(keys))
        return mget(keys)

    monkeypatch.setattr(auth.sessions, "mget", record)
    selects.clear()
    assert live.revalidate([first, second, expired]) == {first, second}
    assert reads == [3] and len(selects) == 1
    with peer.websocket_connect(new + "/live") as socket:
        assert socket.receive_json()["type"] == "ready"
        # Bypass all notification paths to simulate a missed invalidation.
        with Session(test_engine) as db, db.begin():
            grant = db.scalar(select(Grant).where(Grant.user_id == uid))
            grant.role = "editor"
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
        assert closed.value.code == 4403
    assert live.revalidate([first, second]) == {first}


def test_keyset_pages_preserve_history_and_timestamp_ties(test_engine):
    client, _ = account()
    uid = UUID(client.get("/auth/me").json()["id"])
    docs = [seed(test_engine, uid) for _ in range(3)]

    def collect(url):
        ids = []
        after = None
        while True:
            result = client.get(url, params={"limit": 1, **({"after": after} if after else {})})
            assert result.status_code == 200 and len(result.json()) == 1
            value = result.json()[0]["id"]
            assert value not in ids
            ids.append(value)
            after = result.headers.get("x-next-cursor")
            if not after:
                return ids

    assert set(collect("/documents")) == {new.split("/")[-1] for _, new in docs}
    old, new = docs[0]
    assert collect(old + "/versions") == [new.split("/")[-1], old.split("/")[-1]]
    notes = old + "/annotations"
    assert client.post(notes, json=RECT | {"page": 2}).status_code == 201
    ids = [client.post(notes, json=RECT).json()["id"] for _ in range(3)]
    from models import Annotation
    with Session(test_engine) as db, db.begin():
        rows = db.scalars(select(Annotation).where(Annotation.document_id == UUID(old.split("/")[-1]))).all()
        for row in rows:
            row.created_at = rows[0].created_at
    assert collect(notes) == sorted(ids)
    first = client.get(notes + "?limit=1")
    assert client.post(notes, json=RECT).status_code == 201
    rest = client.get(notes, params={"after": first.headers["x-next-cursor"]})
    assert [row["id"] for row in rest.json()] == sorted(ids)[1:]
    assert len(collect(notes)) == 4
    assert client.get(notes + "?after=invalid").status_code == 422
    assert client.get("/documents?limit=101").status_code == 422
