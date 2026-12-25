"""Exercise offline recovery against disposable state, including cases where cleanup must refuse to act."""

from datetime import datetime, timedelta, timezone
from io import BytesIO
from uuid import uuid4

import pymupdf
import pytest
from fastapi import UploadFile
from botocore.exceptions import ReadTimeoutError
from PIL import Image
from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import cleanup_uploads as cleanup
import database
import maintenance
import storage
from config import settings
from models import Document
from uploads import validate_upload


@pytest.fixture(scope="module")
def bucket():
    name = "review-test-" + uuid4().hex
    assert name != settings.s3_bucket
    s3 = storage.s3_client()
    s3.create_bucket(Bucket=name)
    try:
        yield name
    finally:
        s3.delete_bucket(Bucket=name)


@pytest.fixture(autouse=True)
def isolate(test_engine, bucket, tmp_path, monkeypatch):
    assert test_engine.url.database.startswith("review_test_")
    assert database.engine is test_engine
    monkeypatch.setattr(settings, "s3_bucket", bucket)
    monkeypatch.setattr(maintenance, "LOCK_FILE", tmp_path / "maintenance.lock")
    try:
        yield
    finally:
        with test_engine.begin() as conn:
            conn.execute(delete(Document))
        s3 = storage.s3_client()
        for item in s3.list_objects_v2(Bucket=bucket).get("Contents", []):
            s3.delete_object(Bucket=bucket, Key=item["Key"])


@pytest.fixture
def aged(monkeypatch):
    # Move the observation time past the grace period, including real S3 timestamps.
    monkeypatch.setattr(cleanup, "stale_before", lambda: datetime.now(timezone.utc) + timedelta(minutes=1))


def seed(session, state="pending", *, stored=True, owner=None):
    buf = BytesIO()
    Image.new("RGB", (32, 16)).save(buf, format="PNG")
    data = buf.getvalue()
    uid = uuid4()
    key = f"documents/{uid}/original.png"
    if state:
        session.add(Document(id=uid, status=state, object_key=key, original_filename="test.png",
                             content_type="image/png", width=32, height=16, size_bytes=len(data)))
    identity = database.database_identity(session)
    session.commit()
    if stored:
        storage.put_image(key, data, "image/png", owner or storage.owner_tag(identity, key))
    return uid, key


def test_pending_inspection_queries(session, aged, selects):
    for _ in range(12):
        seed(session, stored=False)
    selects.clear()
    assert len(cleanup.reconcile()) == 12
    assert len(selects) == 2  # database identity and pending references


def test_default_inspection_and_idempotent_recovery(session, aged):
    ready, ready_key = seed(session, "ready")
    pending, pending_key = seed(session)
    empty, empty_key = seed(session, stored=False)
    _, orphan = seed(session, None)
    findings = cleanup.reconcile()
    assert {item.key: item.action for item in findings} == {
        pending_key: "promote", empty_key: "remove-pending", orphan: "remove-orphan",
    }
    assert session.get(Document, pending).status == "pending"
    assert session.get(Document, empty) and cleanup.head(orphan)
    session.close()
    assert cleanup.reconcile(apply=True) == findings
    assert cleanup.reconcile(apply=True) == []
    assert session.get(Document, ready).status == session.get(Document, pending).status == "ready"
    assert session.get(Document, empty) is None
    assert cleanup.head(orphan) is None
    assert cleanup.head(ready_key) and cleanup.head(pending_key)


def test_pdf_promotion_checks_pages_and_protects_previews(session, aged, bucket):
    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.new_page()
        doc, data = validate_upload(UploadFile(BytesIO(pdf.tobytes()), filename="proof.pdf"))
    identity = database.database_identity(session)
    owner = storage.owner_tag(identity, doc.object_key)
    storage.put_image(doc.object_key, data, doc.content_type, owner)
    doc.page_count = 1
    session.add(doc)
    doc_id = doc.id
    session.commit()
    assert cleanup.reconcile(apply=True)[0].action == "uncertain"
    doc.page_count = 2
    session.commit()
    assert cleanup.reconcile(apply=True)[0].action == "promote"
    assert session.get(Document, doc_id).status == "ready"
    session.close()
    key = f"thumbnails/{doc_id}.png"
    storage.put_image(key, b"private preview", "image/png", storage.owner_tag(identity, key))
    assert cleanup.reconcile(apply=True) == []
    assert cleanup.head(key)


def test_grace_period(session):
    pending, key = seed(session)
    missing, _ = seed(session, stored=False)
    _, orphan = seed(session, None)
    cleanup.reconcile(apply=True)
    assert session.get(Document, pending).status == "pending"
    assert session.get(Document, missing) and cleanup.head(key) and cleanup.head(orphan)


def test_unknown_ownership_protected(session, aged, bucket):
    pending, key = seed(session, owner="other")
    _, orphan = seed(session, None, owner="other")
    unknown = "documents/unrecognized.bin"
    storage.s3_client().put_object(Bucket=bucket, Key=unknown, Body=b"unrelated")
    results = cleanup.reconcile(apply=True)
    assert {item.action for item in results} == {"uncertain", "unrecognized"}
    assert session.get(Document, pending).status == "pending"
    assert all(cleanup.head(k) for k in (key, orphan, unknown))


def test_missing_ready_blocks_apply(session, aged):
    ready, _ = seed(session, "ready", stored=False)
    _, orphan = seed(session, None)
    with pytest.raises(cleanup.UnsafeState):
        cleanup.reconcile(apply=True)
    assert session.get(Document, ready).status == "ready"
    assert cleanup.head(orphan)


def test_lock_exclusion_and_dry_run():
    with maintenance.guard(), maintenance.guard():
        assert cleanup.reconcile() == []
        with pytest.raises(maintenance.MaintenanceBusy):
            cleanup.reconcile(apply=True)
    with maintenance.guard(exclusive=True):
        with pytest.raises(maintenance.MaintenanceBusy):
            with maintenance.guard():
                pytest.fail("API entered during maintenance")


def test_missing_lock_directory_refuses_apply(monkeypatch, tmp_path):
    monkeypatch.setattr(maintenance, "LOCK_FILE", tmp_path / "missing" / "lock")
    with pytest.raises(maintenance.MaintenanceBusy):
        cleanup.reconcile(apply=True)


def test_lost_commit_acknowledgement_never_deletes_image(session, aged):
    from sqlalchemy import event

    pending, key = seed(session)

    def lost_ack(db):
        raise SQLAlchemyError("lost acknowledgement")

    event.listen(Session, "after_commit", lost_ack)
    try:
        with pytest.raises(SQLAlchemyError):
            cleanup.reconcile(apply=True)
    finally:
        event.remove(Session, "after_commit", lost_ack)
    assert cleanup.head(key)
    assert session.get(Document, pending).status == "ready"
    assert cleanup.reconcile() == []


def test_storage_failure_aborts_before_changes(session, aged, monkeypatch):
    pending, _ = seed(session, stored=False)
    _, orphan = seed(session, None)

    def fail(**kwargs):
        raise ReadTimeoutError(endpoint_url="http://test")

    monkeypatch.setattr(storage.s3_client(), "get_object", fail)
    with pytest.raises(ReadTimeoutError):
        cleanup.reconcile(apply=True)
    assert session.get(Document, pending) and cleanup.head(orphan)


def test_unknown_database_state_aborts_delete(session, aged, monkeypatch):
    _, orphan = seed(session, None)

    def fail(*args):
        raise SQLAlchemyError("connection lost")

    monkeypatch.setattr(Session, "scalar", fail)
    with pytest.raises(SQLAlchemyError):
        cleanup.reconcile(apply=True)
    assert cleanup.head(orphan)


def test_orphan_replaced_during_scan(session, bucket, aged, monkeypatch):
    _, key = seed(session, None)
    original = storage.delete_image

    def replace(*args):
        storage.s3_client().put_object(Bucket=bucket, Key=key, Body=b"replacement")
        return original(*args)

    monkeypatch.setattr(storage, "delete_image", replace)
    with pytest.raises(cleanup.UnsafeState):
        cleanup.reconcile(apply=True)
    assert cleanup.head(key)["ContentLength"] == len(b"replacement")

def test_cli_dry_run_and_live_api_exclusion(session, test_engine, bucket):
    import asyncio
    import os
    from pathlib import Path
    import subprocess
    import sys
    from main import app

    pending, _ = seed(session, stored=False)
    doc = session.get(Document, pending)
    doc.created_at = datetime.now(timezone.utc) - timedelta(days=1)
    session.commit()

    def run(*flags):
        return subprocess.run(
            [sys.executable, "-c", (
                "import maintenance,cleanup_uploads,sys,pathlib;"
                "maintenance.LOCK_FILE=pathlib.Path(sys.argv.pop(1));cleanup_uploads.main()"
            ), str(maintenance.LOCK_FILE), *flags],
            env=dict(os.environ, POSTGRES_DB=test_engine.url.database, S3_BUCKET=bucket),
            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=25,
        )

    async def while_running():
        async with app.router.lifespan_context(app):
            inspected = run("--dry-run")
            assert inspected.returncode == 0 and "remove-pending" in inspected.stdout
            refused = run("--apply")
            assert refused.returncode != 0 and "Refused" in refused.stderr

    asyncio.run(while_running())
    assert "Dry run" in run().stdout
    assert session.get(Document, pending)
    session.close()
    assert run("--apply").returncode == 0
    assert session.get(Document, pending) is None


def test_uncommitted_document_write_blocks_apply(session, aged):
    _, orphan = seed(session, None)
    session.add(Document(original_filename="test.png", object_key=orphan, content_type="image/png",
                         width=32, height=16, size_bytes=200, status="ready"))
    session.flush()
    with pytest.raises(SQLAlchemyError):
        cleanup.reconcile(apply=True)
    assert cleanup.head(orphan)


def test_conditional_delete_rejects_last_second_change(session, aged, bucket, monkeypatch):
    from botocore.exceptions import ClientError

    _, key = seed(session, None)
    s3 = storage.s3_client()
    original = s3.delete_object

    def replace(**kwargs):
        s3.put_object(Bucket=bucket, Key=key, Body=b"new content")
        return original(**kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(s3, "delete_object", replace)
        with pytest.raises(ClientError) as exc:
            cleanup.reconcile(apply=True)
        assert exc.value.response["Error"]["Code"] == "PreconditionFailed"
    assert cleanup.head(key)["ContentLength"] == len(b"new content")

def test_interrupted_real_upload_can_be_completed(owner, session, aged, monkeypatch):
    from fastapi import UploadFile
    from uploads import save_upload

    put = storage.put_image

    def lost_response(*args):
        put(*args)
        raise ReadTimeoutError(endpoint_url="http://test")

    data = BytesIO()
    Image.new("RGB", (60, 30)).save(data, format="PNG")
    data.seek(0)
    monkeypatch.setattr(storage, "put_image", lost_response)
    with pytest.raises(ReadTimeoutError):
        save_upload(session, UploadFile(data, filename="interrupted.png"), owner[0])
    session.close()
    assert [item.action for item in cleanup.reconcile(apply=True)] == ["promote"]
    doc = session.scalars(select(Document)).one()
    assert doc.status == "ready" and cleanup.head(doc.object_key)


def test_mismatched_content_is_reported_and_retained(session, aged, bucket):
    doc_id, key = seed(session)
    s3 = storage.s3_client()
    original = cleanup.head(key)
    s3.put_object(Bucket=bucket, Key=key, Body=b"changed", Metadata=original["Metadata"])
    assert [item.action for item in cleanup.reconcile(apply=True)] == ["uncertain"]
    assert session.get(Document, doc_id).status == "pending"
    assert cleanup.head(key)["ContentLength"] == 7
