"""First-page previews. PostgreSQL owns the work state, Redis queues only UUIDs."""
import argparse
import logging
import re
from datetime import timedelta
from hashlib import sha256
from urllib.parse import quote
from uuid import UUID

import pymupdf
from botocore.exceptions import ClientError
from celery import Celery, signals
from sqlalchemy import and_, func, or_, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import database
import storage
from config import settings
from models import Document

logger = logging.getLogger(__name__)
password = quote(settings.redis_password.get_secret_value(), safe="")
app = Celery("review", broker=f"redis://:{password}@{settings.redis_host}:{settings.redis_port}/1")
app.conf.update(
    task_default_queue=f"review.{settings.postgres_db}.thumbnails",
    task_ignore_result=True,
    task_publish_retry=False,
    accept_content=["json"],
    worker_prefetch_multiplier=1,
    broker_transport_options={"socket_connect_timeout": 2, "socket_timeout": 3,
                              "visibility_timeout": 180},
)
PDF = "application/pdf"
STALE = timedelta(minutes=5)
RETRIES = 3


class SafeFormatter(logging.Formatter):
    def __init__(self, formatter):
        super().__init__()
        self.formatter = formatter or logging.Formatter()

    def format(self, record):
        line = self.formatter.format(record)
        for secret in (settings.redis_password, settings.postgres_password,
                       settings.s3_access_key, settings.s3_secret_key):
            line = line.replace(secret.get_secret_value(), "[redacted]")
        return re.sub(r"(?:https?|redis|postgresql[^:]*)://\S+", "[url]", line)


@signals.after_setup_logger.connect
@signals.after_setup_task_logger.connect
def protect_logs(logger, **kwargs):
    for handler in logger.handlers:
        handler.setFormatter(SafeFormatter(handler.formatter))


def thumbnail_key(doc_id: UUID) -> str:
    # Separate from the original-only offline cleanup namespace.
    return f"thumbnails/{doc_id}.png"


def enqueue(doc_id: UUID) -> bool:
    """Send only the committed version ID. A broker outage leaves recoverable work in PostgreSQL."""
    try:
        generate.apply_async(args=[str(doc_id)], retry=False)
        return True
    except Exception:
        # Dispatch acknowledgement can be lost. Keep the durable pending record.
        logger.warning("Thumbnail dispatch unconfirmed for %s. Run thumbnail recovery.", doc_id)
        return False


def eligible():
    """Allow pending work and abandoned claims to be picked up again."""
    return and_(Document.status == "ready", Document.content_type == PDF,
                or_(Document.thumbnail_status == "pending",
                    and_(Document.thumbnail_status == "processing",
                         Document.thumbnail_started_at < func.now() - STALE)))


def render(doc_id, original, identity):
    """Create a version-specific preview and verify any existing object left by a previous attempt."""
    s3 = storage.s3_client()
    response = s3.get_object(Bucket=settings.s3_bucket, Key=original)
    with response["Body"] as stream:
        data = stream.read(settings.max_upload_bytes + 1)
    meta = response["Metadata"]
    if (len(data) > settings.max_upload_bytes
            or meta.get("review-owner") != storage.owner_tag(identity, original)
            or meta.get("review-sha256") != sha256(data).hexdigest()):
        raise ValueError("Original failed ownership or integrity check")
    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        page = pdf[0]
        scale = 240 / max(page.rect.width, page.rect.height)
        png = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False).tobytes("png")
    key = thumbnail_key(doc_id)
    owner = storage.owner_tag(identity, key)
    try:
        storage.put_image(key, png, "image/png", owner)
    except ClientError as exc:
        if exc.response["ResponseMetadata"]["HTTPStatusCode"] != 412:
            raise
        # Previous PUT may have succeeded just before a worker crash.
        response = s3.get_object(Bucket=settings.s3_bucket, Key=key)
        with response["Body"] as stream:
            stored = stream.read(len(png) + 1)
        existing = response["Metadata"]
        if (stored != png or existing.get("review-owner") != owner or
                existing.get("review-sha256") != sha256(png).hexdigest()):
            raise ValueError("Conflicting thumbnail object") from None


def finish(doc_id, started, status):
    """Match the claim timestamp so a delayed worker cannot finish a newer attempt's job."""
    # A delayed task cannot finalize a newer claim.
    with Session(database.engine) as db, db.begin():
        updated = db.execute(update(Document).where(
            Document.id == doc_id, Document.thumbnail_status == "processing",
            Document.thumbnail_started_at == started,
        ).values(thumbnail_status=status, thumbnail_started_at=None))
        return updated.rowcount == 1


# Late acknowledgement allows redelivery. The SQL claim and conditional object write must
# also tolerate a worker stopping between the PNG upload and the final database update.
@app.task(bind=True, name="review.thumbnail", acks_late=True, max_retries=RETRIES,
          soft_time_limit=75, time_limit=90)
def generate(self, document_id: str):
    """Claim a revision in a short transaction and perform rendering outside that transaction."""
    doc_id = UUID(document_id)
    logger.info("Rendering thumbnail document=%s task=%s attempt=%s",
                doc_id, self.request.id, self.request.retries + 1)
    started = None
    try:
        with Session(database.engine) as db, db.begin():
            claim = db.execute(update(Document).where(Document.id == doc_id, eligible())
                .values(thumbnail_status="processing", thumbnail_started_at=func.clock_timestamp())
                .returning(Document.object_key, Document.thumbnail_started_at)).first()
            if claim is None:
                return
            original, started = claim
            identity = database.database_identity(db)
        # No database transaction spans download, rasterization or upload.
        render(doc_id, original, identity)
        if finish(doc_id, started, "ready"):
            logger.info("Thumbnail ready document=%s task=%s", doc_id, self.request.id)
        else:
            logger.info("Superseded thumbnail claim document=%s task=%s", doc_id, self.request.id)
    except (SQLAlchemyError, *storage.STORAGE_ERRORS) as exc:
        retry = self.request.retries < RETRIES
        if started is not None:
            finish(doc_id, started, "pending" if retry else "failed")
        if retry:
            logger.warning("Retrying thumbnail document=%s error=%s", doc_id, type(exc).__name__)
            raise self.retry(countdown=2 ** (self.request.retries + 1),
                             exc=RuntimeError(type(exc).__name__)) from None
        raise RuntimeError("Thumbnail retries exhausted for " + str(doc_id)) from None
    except Exception as exc:
        if started is not None:
            finish(doc_id, started, "failed")
        raise RuntimeError(f"Thumbnail failed for {doc_id} ({type(exc).__name__})") from None


def recover():
    """Requeue work from database state independently of the broker's delivery history."""
    with Session(database.engine) as db, db.begin():
        ids = db.scalars(update(Document).where(or_(
            eligible(),
            and_(Document.status == "ready", Document.content_type == PDF,
                 Document.thumbnail_status == "failed"),
        )).values(thumbnail_status="pending", thumbnail_started_at=None).returning(Document.id)).all()
    return sum(enqueue(doc_id) for doc_id in ids), len(ids)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recover", action="store_true", required=True)
    parser.parse_args()
    sent, total = recover()
    print(f"Dispatched {sent} of {total} eligible PDF thumbnails")
    raise SystemExit(int(sent != total))
