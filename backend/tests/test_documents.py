"""Exercise file validation, revision allocation, storage compensation and preview jobs."""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from io import BytesIO
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx2 as httpx
import pymupdf
import pytest
from botocore.exceptions import ClientError, ReadTimeoutError
from PIL import Image
from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import storage
import thumbnails
import uploads
from config import settings
from main import app
from models import Document, Reply

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(scope="module")
def bucket():
    s3 = storage.s3_client()
    name = f"review-test-{uuid4().hex}"
    assert name != settings.s3_bucket
    s3.create_bucket(Bucket=name)
    try:
        yield name
    finally:
        s3.delete_bucket(Bucket=name)


def keys(bucket):
    page = storage.s3_client().list_objects_v2(Bucket=bucket)
    return [obj["Key"] for obj in page.get("Contents", [])]


@pytest.fixture
async def client(test_engine, bucket, monkeypatch, owner):
    assert test_engine.url.database.startswith("review_test_")
    monkeypatch.setattr(settings, "s3_bucket", bucket)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test", headers=owner[1]) as api:
            yield api
    finally:
        with test_engine.begin() as conn:
            conn.execute(delete(Reply))
            conn.execute(delete(Document))
        for key in keys(bucket):
            storage.s3_client().delete_object(Bucket=bucket, Key=key)


async def test_revision_permissions(client):
    from auth import ORIGINS, issue_challenge
    original = (await upload(client)).json()
    path = "/documents/" + original["id"]
    email = f"{uuid4()}@example.org"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                 headers={"Origin": ORIGINS[1], "X-Review-CSRF": "sign-in"}) as peer:
        credentials = dict(email=email, password=uuid4().hex)
        assert (await peer.post("/auth/register", json=dict(name="Editor", **credentials))).status_code == 202
        user = await peer.post("/auth/login", json=credentials)
        peer.headers["X-Review-CSRF"] = user.json()["csrf"]
        token = issue_challenge(UUID(user.json()["id"]))
        assert (await peer.post("/auth/verify-email", json={"code": token})).status_code == 200
        for role in ("viewer", "reviewer", "editor"):
            assert (await client.put(path + "/collaborators", json=dict(email=email, role=role))).status_code == 204
            response = await peer.post(path + "/versions", data={"notes": "Fixed"},
                                       files={"file": ("update.png", image(), "image/png")})
            if role != "editor":
                assert response.status_code == 403
            else:
                assert response.status_code == 201
                assert response.json()["revision_notes"] == "Fixed"
                assert response.json()["version_number"] == 2


async def test_concurrent_versions_and_failed_promotion(client, monkeypatch, bucket):
    first = (await upload(client)).json()
    assert first["version_number"] == 1 and first["series_id"] == first["id"]
    path = "/documents/" + first["series_id"] + "/versions"

    async def revise(name):
        return await client.post(path, files={"file": (name, image(), "image/png")})

    responses = await asyncio.gather(revise("a.png"), revise("b.png"))
    assert all(r.status_code == 201 for r in responses)
    assert sorted(r.json()["version_number"] for r in responses) == [2, 3]
    history = (await client.get(path)).json()
    assert [v["version_number"] for v in history] == [3, 2, 1]
    assert len(keys(bucket)) == 3
    assert history[-1] == first
    with monkeypatch.context() as failure:
        fail_commit(failure, attempt=2)
        assert (await revise("failed.png")).status_code == 503
    assert len(keys(bucket)) == 3
    assert (await client.get(path)).json() == history
    assert (await client.get("/documents")).json() == history[:1]
    assert (await revise("retry.png")).json()["version_number"] == 5


async def test_version_threads_and_delayed_thumbnails(owner, client, monkeypatch, bucket):
    monkeypatch.setattr(thumbnails.generate, "apply_async", lambda **_: None)
    first = (await upload(client, pdf_data(), "one.pdf", "application/pdf")).json()
    old = "/documents/" + first["id"]
    second = (await client.post(old + "/versions", files={
        "file": ("two.pdf", pdf_data(pages=3), "application/pdf")
    })).json()
    new = "/documents/" + second["id"]
    thumbnails.generate.run(second["id"])
    assert (await client.get(old)).json()["thumbnail_status"] == "pending"
    assert (await client.get(new)).json()["thumbnail_status"] == "ready"
    thumbnails.generate.run(first["id"])
    assert {key for key in keys(bucket) if key.startswith("thumbnails/")} == {
        thumbnails.thumbnail_key(UUID(item["id"])) for item in (first, second)
    }
    assert (await client.get(old)).json()["page_count"] == 2
    assert (await client.get(new)).json()["page_count"] == 3
    note = (await client.post(old + "/annotations", json=dict(
        x=0, y=0, width=1, height=1, page=2, comment="Old only"))).json()
    path = "/annotations/" + note["id"]
    author = str(owner[0])
    body = {"comment": "First"}
    assert (await client.post(new + path + "/replies?page=2", json=body)).status_code == 404
    assert (await client.post(old + path + "/replies", json=body)).status_code == 404
    for comment in ["First", "Second"]:
        response = await client.post(old + path + "/replies?page=2", json=body | {"comment": comment})
        assert response.status_code == 201
    assert (await client.delete(old + path + "?page=2")).status_code == 409
    for resolved in [True, False]:
        assert (await client.patch(old + path + "?page=2", json={"resolved": resolved})).status_code == 200
        saved, = (await client.get(old + "/annotations?page=2")).json()
        assert saved["resolved"] is resolved
        assert [r["comment"] for r in saved["replies"]] == ["First", "Second"]
        assert len({r["id"] for r in saved["replies"]}) == 2
        assert all(r["author"]["id"] == author and r["reviewer_id"] is None and r["created_at"] for r in saved["replies"])
    assert (await client.get(new + "/annotations?page=2")).json() == []


def image(fmt="PNG", **options):
    output = BytesIO()
    Image.new("RGB", (40, 30), "blue").save(output, format=fmt, **options)
    return output.getvalue()


async def upload(client, data=None, name="mock.png", mime="image/png"):
    return await client.post(
        "/documents", files={"file": (name, image() if data is None else data, mime)}
    )


@pytest.mark.parametrize(("fmt", "suffix", "mime"), [
    ("PNG", "png", "image/png"),
    ("JPEG", "jpg", "image/jpeg"),
    ("WEBP", "webp", "image/webp"),
])
async def test_round_trip(client, session, bucket, fmt, suffix, mime):
    data = image(fmt)
    name = f"mock.{suffix}"
    response = await upload(client, data, name, mime)
    assert response.status_code == 201
    meta = response.json()
    assert set(meta) == {"role", "revision_notes", "id", "series_id", "version_number", "original_filename", "content_type", "size_bytes",
                         "width", "height", "created_at", "page_count", "thumbnail_status"}
    assert meta["page_count"] == 1 and meta["thumbnail_status"] == "none"
    assert meta["original_filename"] == name and meta["content_type"] == mime
    assert meta["size_bytes"] == len(data)
    assert (meta["width"], meta["height"]) == (40, 30)
    doc = session.get(Document, UUID(meta["id"]))
    assert doc.status == "ready"
    assert doc.object_key == f"documents/{doc.id}/original.{suffix}"
    assert keys(bucket) == [doc.object_key]
    assert (await client.get("/documents")).json() == [meta]
    assert (await client.get(f"/documents/{doc.id}")).json() == meta

    link = await client.get(f"/documents/{doc.id}/image-url")
    assert link.status_code == 200 and link.headers["cache-control"] == "no-store"
    url = link.json()["url"]
    ttl = min(settings.s3_presigned_url_ttl, 60)
    assert link.json()["expires_in"] == ttl
    assert parse_qs(urlsplit(url).query)["X-Amz-Expires"] == [str(ttl)]
    async with httpx.AsyncClient(trust_env=False) as browser:
        result = await browser.get(url)
        assert result.status_code == 200 and result.content == data
        assert result.headers["content-type"] == mime
        assert (await browser.get(url.split("?")[0])).status_code == 403


async def test_exif_and_duplicate_names(client, bucket):
    exif = Image.Exif()
    exif[274] = 6
    data = image("JPEG", exif=exif)
    first, second = [(await upload(client, data, "same.JPEG", "application/octet-stream")).json()
                     for _ in range(2)]
    assert first["id"] != second["id"] and len(keys(bucket)) == 2
    assert (first["width"], first["height"]) == (30, 40)
    assert (await client.get("/documents")).json() == [second, first]


async def test_unknown_and_pending_hidden(client, session):
    doc = Document(original_filename="hidden.png", object_key="pending", content_type="image/png",
                   size_bytes=10, width=10, height=10)
    session.add(doc)
    session.commit()
    assert (await client.get("/documents")).json() == []
    for identifier in [uuid4(), doc.id]:
        for suffix in ["", "/image-url"]:
            assert (await client.get(f"/documents/{identifier}{suffix}")).status_code == 404
    assert (await client.get("/documents/invalid-uuid")).status_code == 422


@pytest.mark.parametrize(("data", "name", "mime", "code"), [
    (b"", "empty.png", "image/png", 400),
    (b"not an image", "fake.jpg", "image/jpeg", 415),
    (b"<svg/>", "mock.svg", "image/svg+xml", 415),
    (image("GIF"), "fake.png", "image/png", 415),
    (image()[:-12], "corrupt.png", "image/png", 400),
    (image("JPEG")[:-12], "corrupt.jpg", "image/jpeg", 400),
    (image(), "bad.jpg", "image/jpeg", 415),
    (image(), "mock.png", "image/jpeg", 415),
    (image(), "../bad.png", "image/png", 400),
    (image(), "a" * 252 + ".png", "image/png", 400),
    (image("WEBP", save_all=True, append_images=[Image.new("RGB", (40, 30), "red")]),
     "animated.webp", "image/webp", 415),
])
async def test_rejected_uploads(client, session, bucket, data, name, mime, code):
    assert (await upload(client, data, name, mime)).status_code == code
    assert session.scalar(select(Document)) is None
    assert not keys(bucket)


async def test_form_fields(client):
    assert (await client.post("/documents")).status_code == 422
    part = ("file", ("test.png", image(), "image/png"))
    assert (await client.post("/documents", files=[part, part])).status_code == 400


async def test_limits_and_boundary(client, monkeypatch):
    data = image()
    monkeypatch.setattr(settings, "max_image_pixels", 1199)
    assert (await upload(client, data)).status_code == 413
    monkeypatch.setattr(settings, "max_image_pixels", 1200)
    monkeypatch.setattr(settings, "max_upload_bytes", len(data))
    assert (await upload(client, data + b"x")).status_code == 413
    assert (await upload(client, data)).status_code == 201


@pytest.mark.parametrize("length", [None, "50", "100000"])
async def test_request_limit(client, length, monkeypatch):
    monkeypatch.setattr(settings, "max_upload_bytes", 1000)
    sent = []

    async def chunks():
        sent.append(True)
        yield b'--abc\r\nContent-Disposition: form-data; name="file"; filename="x.png"\r\n\r\n'
        yield b"a" * 40000
        yield b"a" * 30000
        pytest.fail("Oversized stream should have stopped before the next chunk")

    headers = {"Content-Type": "multipart/form-data; boundary=abc"}
    if length:
        headers["Content-Length"] = length
    response = await client.post("/documents", content=chunks(), headers=headers)
    assert response.status_code == 413
    assert response.json()["detail"] == "Request too large"
    assert bool(sent) == (length != "100000")


async def test_short_ttl_and_cors(client, monkeypatch):
    monkeypatch.setattr(settings, "s3_presigned_url_ttl", 2)
    doc_id = (await upload(client)).json()["id"]
    origin = "http://localhost:5173"
    response = await client.get(f"/documents/{doc_id}/image-url", headers={"Origin": origin})
    assert response.headers["access-control-allow-origin"] == origin
    assert response.json()["expires_in"] == 2
    url = response.json()["url"]
    async with httpx.AsyncClient(trust_env=False) as browser:
        assert (await browser.get(url)).status_code == 200
        await asyncio.sleep(3)
        assert (await browser.get(url)).status_code == 403


async def test_pending_committed_before_put(client, test_engine, monkeypatch):
    put = storage.put_image

    def observe(key, data, mime, owner):
        assert test_engine.pool.checkedout() == 0
        with Session(test_engine) as observer:
            pending = observer.scalars(select(Document)).one()
            assert pending.status == "pending" and pending.object_key == key
        return put(key, data, mime, owner)

    monkeypatch.setattr(storage, "put_image", observe)
    assert (await upload(client)).status_code == 201


def fail_commit(monkeypatch, *, attempt, after=False):
    commit = Session.commit
    calls = 0

    def unreliable(self):
        nonlocal calls
        calls += 1
        if calls != attempt or after:
            commit(self)
        if calls == attempt:
            raise SQLAlchemyError("simulated database failure")

    monkeypatch.setattr(Session, "commit", unreliable)


async def test_first_commit_failure(client, monkeypatch, session, bucket):
    fail_commit(monkeypatch, attempt=1)
    response = await upload(client)
    assert response.status_code == 503
    assert "simulated" not in response.text
    assert session.scalar(select(Document)) is None and not keys(bucket)


async def test_put_refused(client, session, monkeypatch, bucket):
    def refuse(*args):
        raise ClientError({"Error": {"Code": "AccessDenied"},
                           "ResponseMetadata": {"HTTPStatusCode": 403}}, "PutObject")

    monkeypatch.setattr(storage, "put_image", refuse)
    assert (await upload(client)).status_code == 503
    assert session.scalar(select(Document)) is None and not keys(bucket)


async def test_existing_object_is_never_overwritten_or_compensated(client, session, monkeypatch, bucket):
    doc_id = uuid4()
    key = f"documents/{doc_id}/original.png"
    storage.put_image(key, b"previous content", "image/png", "other-owner")
    monkeypatch.setattr(uploads, "uuid4", lambda: doc_id)
    assert (await upload(client)).status_code == 503
    assert session.scalar(select(Document)) is None
    original = storage.s3_client().get_object(Bucket=bucket, Key=key)
    assert original["Body"].read() == b"previous content"


async def test_put_timeout_after_storage(client, monkeypatch, session, bucket):
    put = storage.put_image

    def timeout(*args):
        put(*args)
        raise ReadTimeoutError(endpoint_url="http://test")

    monkeypatch.setattr(storage, "put_image", timeout)
    assert (await upload(client)).status_code == 503
    pending = session.scalars(select(Document)).one()
    assert pending.status == "pending" and keys(bucket) == [pending.object_key]
    assert (await client.get("/documents")).json() == []


async def test_failed_promotion_compensated(client, monkeypatch, session, bucket, test_engine):
    fail_commit(monkeypatch, attempt=2)
    remove = storage.delete_image

    def observe(key, etag, owner):
        assert test_engine.pool.checkedout() == 0
        assert keys(bucket) == [key]
        return remove(key, etag, owner)

    monkeypatch.setattr(storage, "delete_image", observe)
    assert (await upload(client)).status_code == 503
    assert session.scalar(select(Document)) is None and not keys(bucket)


async def test_lost_commit_acknowledgement(client, monkeypatch, bucket, session):
    fail_commit(monkeypatch, attempt=2, after=True)
    response = await upload(client)
    assert response.status_code == 201
    ready = session.get(Document, UUID(response.json()["id"]))
    assert ready.status == "ready" and keys(bucket) == [ready.object_key]


async def test_failed_recheck_preserves_valid_image(client, monkeypatch, session, bucket):
    fail_commit(monkeypatch, attempt=2, after=True)

    def fail_read(*args):
        raise SQLAlchemyError("cannot confirm commit")

    monkeypatch.setattr(Session, "scalar", fail_read)
    assert (await upload(client)).status_code == 503
    ready = session.scalars(select(Document)).one()
    assert ready.status == "ready" and keys(bucket) == [ready.object_key]


async def test_failed_cleanup_stays_pending(client, monkeypatch, session, bucket):
    fail_commit(monkeypatch, attempt=2)

    def unavailable(key, etag, owner):
        raise ReadTimeoutError(endpoint_url="http://test")

    monkeypatch.setattr(storage, "delete_image", unavailable)
    assert (await upload(client)).status_code == 503
    pending = session.scalars(select(Document)).one()
    assert pending.status == "pending" and keys(bucket) == [pending.object_key]
    assert (await client.get(f"/documents/{pending.id}/image-url")).status_code == 404


def pdf_data(pages=2, width=300, **options):
    with pymupdf.open() as pdf:
        for number in range(pages):
            page = pdf.new_page(width=width, height=200)
            page.insert_text((20, 40), f"Review {number + 1}")
        return pdf.tobytes(**options)


async def test_pdf_validation(client, bucket, monkeypatch):
    valid = pdf_data()
    for data, status in [
        (b"fake", 415), (b"%PDF-1.7\n%%EOF", 400), (valid[:-12], 400),
        (pdf_data(encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="test"), 400),
        (pdf_data(encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="test", user_pw="reader"), 400),
        (pdf_data(101), 413), (pdf_data(width=5000), 413),
    ]:
        response = await upload(client, data, "check.pdf", "application/pdf")
        assert response.status_code == status
    assert (await upload(client, valid, "fake.png", "image/png")).status_code == 415
    assert (await upload(client, valid, "wrong.pdf", "image/png")).status_code == 415
    monkeypatch.setattr(settings, "max_upload_bytes", len(valid) - 1)
    assert (await upload(client, valid, "limit.pdf", "application/pdf")).status_code == 413
    assert keys(bucket) == []


async def test_pdf_pages_and_thumbnail(client, monkeypatch, test_engine, bucket):
    sent = []

    def capture(args, retry):
        with Session(test_engine) as db:
            assert db.get(Document, UUID(args[0])).status == "ready"
        sent.append(args)

    monkeypatch.setattr(thumbnails.generate, "apply_async", capture)
    data = pdf_data()
    response = await upload(client, data, "proof.pdf", "application/pdf")
    assert response.status_code == 201
    meta = response.json()
    doc_id = meta["id"]
    assert sent == [[doc_id]]
    assert meta["page_count"] == 2 and meta["thumbnail_status"] == "pending"
    url = f"/documents/{doc_id}"
    assert (await client.get(url + "/thumbnail-url")).status_code == 404
    assert keys(bucket) == [f"documents/{doc_id}/original.pdf"]
    notes = url + "/annotations"
    body = dict(x=0, y=0, width=1, height=1, comment="Second page", page=2)
    saved = (await client.post(notes, json=body)).json()
    assert saved["page"] == 2
    assert (await client.get(notes)).json() == []
    assert (await client.get(notes + "?page=2")).json() == [saved]
    for n in [0, 3, -1]:
        assert (await client.post(notes, json=body | {"page": n})).status_code == 422
        assert (await client.get(notes + f"?page={n}")).status_code == 422
    note = notes + "/" + saved["id"]
    assert (await client.delete(note + "?page=1")).status_code == 404
    assert (await client.delete(note + "?page=2")).status_code == 204

    thumbnails.generate.run(doc_id)
    assert (await client.get(url)).json()["thumbnail_status"] == "ready"
    thumbnails.generate.run(doc_id)
    assert len(keys(bucket)) == 2
    async with httpx.AsyncClient(trust_env=False) as browser:
        link = (await client.get(url + "/file-url")).json()["url"]
        assert (await browser.get(link)).content == data
        link = (await client.get(url + "/thumbnail-url")).json()["url"]
        assert (await browser.get(link.split("?")[0])).status_code == 403
        png = (await browser.get(link)).content
        assert Image.open(BytesIO(png)).size == (240, 160)


async def test_thumbnail_retry_and_recovery(client, monkeypatch, test_engine):
    monkeypatch.setattr(thumbnails.generate, "apply_async", lambda **_: None)
    response = await upload(client, pdf_data(), "retry.pdf", "application/pdf")
    doc_id = response.json()["id"]
    url = f"/documents/{doc_id}"
    attempts = []
    render = thumbnails.render

    def fail(*args):
        attempts.append(args[0])
        raise ReadTimeoutError(endpoint_url="http://test")

    monkeypatch.setattr(thumbnails, "render", fail)
    thumbnails.generate.apply(args=[doc_id], throw=False)
    assert len(attempts) == 4
    assert (await client.get(url)).json()["thumbnail_status"] == "failed"
    assert (await client.get(url + "/file-url")).status_code == 200
    assert thumbnails.recover() == (1, 1)
    monkeypatch.setattr(thumbnails, "render", render)
    thumbnails.generate.run(doc_id)
    with Session(test_engine) as db, db.begin():
        row = db.get(Document, UUID(doc_id))
        assert row.thumbnail_status == "ready"
        row.thumbnail_status = "processing"
        row.thumbnail_started_at = datetime.now(timezone.utc)
    assert thumbnails.recover() == (0, 0)
    with Session(test_engine) as db, db.begin():
        db.get(Document, UUID(doc_id)).thumbnail_started_at -= timedelta(minutes=6)
    assert thumbnails.recover() == (1, 1)
    thumbnails.generate.run(doc_id)
    assert (await client.get(url)).json()["thumbnail_status"] == "ready"


async def test_thumbnail_conflict_checks_actual_bytes(client, monkeypatch, bucket, test_engine):
    monkeypatch.setattr(thumbnails.generate, "apply_async", lambda **_: None)
    meta = (await upload(client, pdf_data(), "test.pdf", "application/pdf")).json()
    uid = UUID(meta["id"])
    thumbnails.generate.run(meta["id"])
    key = thumbnails.thumbnail_key(uid)
    s3 = storage.s3_client()
    original = s3.head_object(Bucket=bucket, Key=key)
    s3.put_object(Bucket=bucket, Key=key, Body=b"changed", Metadata=original["Metadata"])
    with Session(test_engine) as db, db.begin():
        db.get(Document, uid).thumbnail_status = "pending"
    with pytest.raises(RuntimeError, match="Thumbnail failed"):
        thumbnails.generate.run(meta["id"])
    assert (await client.get("/documents/" + meta["id"])).json()["thumbnail_status"] == "failed"
    assert s3.head_object(Bucket=bucket, Key=key)["ContentLength"] == len(b"changed")


def test_worker_log_redaction(monkeypatch):
    from pydantic import SecretStr

    monkeypatch.setattr(settings, "redis_password", SecretStr("fake-broker-value"))
    record = logging.LogRecord("worker", logging.INFO, "", 0,
                               "task %s %s https://example.invalid/file?signature=private",
                               ("started", "fake-broker-value"), None)
    assert thumbnails.SafeFormatter(None).format(record) == "task started [redacted] [url]"


async def test_unavailable_queue_keeps_ready_pdf(client, monkeypatch):
    def offline(**_):
        raise ConnectionError()
    monkeypatch.setattr(thumbnails.generate, "apply_async", offline)
    response = await upload(client, pdf_data(), "queue.pdf", "application/pdf")
    assert response.status_code == 201
    assert (await client.get("/documents")).json() == [response.json()]
    assert thumbnails.recover() == (0, 1)


async def test_revoked_during_revision_is_never_promoted(client, bucket, monkeypatch, test_engine):
    import auth
    import cleanup_uploads
    from models import Grant

    first = (await upload(client)).json()
    path = "/documents/" + first["id"]
    email = f"{uuid4()}@example.org"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                 headers={"Origin": auth.ORIGINS[1], "X-Review-CSRF": "sign-in"}) as editor:
        credentials = dict(email=email, password=uuid4().hex)
        assert (await editor.post("/auth/register", json=dict(name="Editor", **credentials))).status_code == 202
        user = (await editor.post("/auth/login", json=credentials)).json()
        editor.headers["X-Review-CSRF"] = user["csrf"]
        uid = UUID(user["id"])
        assert (await editor.post("/auth/verify-email", json={"code": auth.issue_challenge(uid)})).status_code == 200
        assert (await client.put(path + "/collaborators", json=dict(email=email, role="editor"))).status_code == 204
        put = storage.put_image

        def revoke(*args):
            assert test_engine.pool.checkedout() == 0
            with test_engine.begin() as conn:
                conn.execute(delete(Grant).where(Grant.user_id == uid))
            return put(*args)

        monkeypatch.setattr(storage, "put_image", revoke)
        monkeypatch.setattr(storage, "delete_image", lambda *_: False)
        result = await editor.post(path + "/versions", files={"file": ("new.png", image(), "image/png")})
        assert result.status_code == 403
        assert (await client.get(path + "/versions")).json() == [first]
        monkeypatch.setattr(cleanup_uploads, "stale_before", lambda: datetime.now(timezone.utc) + timedelta(days=1))
        assert [f.action for f in cleanup_uploads.reconcile()] == ["protected"]
        assert len(keys(bucket)) == 2


async def test_concurrent_thread_changes(client):
    doc = (await upload(client)).json()
    url = f"/documents/{doc['id']}/annotations"
    note = (await client.post(url, json=dict(x=0, y=0, width=1, height=1, comment="Check"))).json()
    thread = url + "/" + note["id"]
    replies = await asyncio.gather(*(client.post(thread + "/replies", json={"comment": str(i)}) for i in range(5)))
    assert all(response.status_code == 201 for response in replies)
    correction = dict(comment="Updated", reference_id=doc["id"], reference_page=1, submit=True)
    assert (await client.post(thread + "/replies", json=correction)).status_code == 201
    results = await asyncio.gather(*(client.patch(thread, json=dict(expected="awaiting", resolved=value))
                                     for value in (True, False)))
    assert sorted(r.status_code for r in results) == [200, 409]
    saved, = (await client.get(url)).json()
    assert len(saved["replies"]) == 6
    assert saved == next(r.json() for r in results if r.status_code == 200)


async def test_owner_quota_serializes_originals_and_revisions(client, monkeypatch, bucket):
    data = image()
    monkeypatch.setattr(settings, "storage_quota_bytes", 2 * len(data))
    first = (await upload(client, data)).json()
    url = "/documents/" + first["series_id"] + "/versions"
    revision = client.post(url, files={"file": ("next.png", data, "image/png")})
    responses = await asyncio.gather(upload(client, data), revision)
    assert sorted(r.status_code for r in responses) == [201, 409]
    assert len(keys(bucket)) == 2
    assert (await upload(client, data)).status_code == 409


async def test_quota_released_on_refusal_and_offline_recovery(client, monkeypatch, tmp_path):
    import cleanup_uploads
    import maintenance

    monkeypatch.setattr(maintenance, "LOCK_FILE", tmp_path / "quota.lock")
    monkeypatch.setattr(settings, "storage_quota_bytes", len(image()))

    def refused(*args):
        raise ClientError({"Error": {"Code": "AccessDenied"},
                           "ResponseMetadata": {"HTTPStatusCode": 403}}, "PutObject")

    def interrupted(*args):
        raise ReadTimeoutError(endpoint_url="http://test")

    with monkeypatch.context() as patch:
        patch.setattr(storage, "put_image", refused)
        assert (await upload(client)).status_code == 503
        patch.setattr(storage, "put_image", interrupted)
        assert (await upload(client)).status_code == 503
    assert (await upload(client)).status_code == 409
    monkeypatch.setattr(cleanup_uploads, "stale_before", lambda: datetime.now(timezone.utc) + timedelta(days=1))
    assert [f.action for f in cleanup_uploads.reconcile(apply=True)] == ["remove-pending"]
    assert (await upload(client)).status_code == 201


async def test_upload_budgets_are_separate(client, monkeypatch):
    monkeypatch.setattr(settings, "uploads_per_minute", 1)
    monkeypatch.setattr(settings, "revisions_per_minute", 1)
    first = await upload(client)
    assert first.status_code == 201
    assert (await upload(client)).status_code == 429
    url = "/documents/" + first.json()["series_id"] + "/versions"
    for status in (201, 429):
        assert (await client.post(url, files={"file": ("next.png", image(), "image/png")})).status_code == status
