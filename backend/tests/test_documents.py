import asyncio
from io import BytesIO
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx
import pytest
from botocore.exceptions import ClientError, ReadTimeoutError
from PIL import Image
from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import storage
import uploads
from config import settings
from main import app
from models import Document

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
async def client(test_engine, bucket, monkeypatch):
    assert test_engine.url.database.startswith("review_test_")
    monkeypatch.setattr(settings, "s3_bucket", bucket)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as api:
            yield api
    finally:
        with test_engine.begin() as conn:
            conn.execute(delete(Document))
        for key in keys(bucket):
            storage.s3_client().delete_object(Bucket=bucket, Key=key)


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
    assert set(meta) == {"id", "original_filename", "content_type", "size_bytes",
                         "width", "height", "created_at"}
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
    ttl = settings.s3_presigned_url_ttl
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
