"""Validate originals and coordinate the two database transactions around each storage write."""

import logging
from io import BytesIO
from math import ceil, isfinite
from pathlib import PurePath
from threading import Lock
from uuid import UUID, uuid4

import pymupdf
from botocore.exceptions import ClientError
from fastapi import HTTPException, UploadFile
from PIL import Image, UnidentifiedImageError
from sqlalchemy import delete, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

import storage
from access import require, role_for
from config import settings
from database import database_identity
from models import Document, DocumentSeries, User
from schemas import DocumentOut

logger = logging.getLogger(__name__)


class RequestSizeLimit:
    """Bound write bodies before parsing, including chunked requests."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http" or scope["method"] not in {"POST", "PUT", "PATCH", "DELETE"}:
            return await self.app(scope, receive, send)

        headers = Headers(scope=scope)
        multipart = headers.get("content-type", "").lower().startswith("multipart/form-data")
        limit = settings.max_request_bytes if multipart and scope["method"] == "POST" else 64 * 1024
        length = headers.get("content-length")
        if length is not None:
            if not length.isascii() or not length.isdecimal() or len(length) > 20:
                return await JSONResponse({"detail": "Invalid Content-Length"}, 400)(scope, receive, send)
            if int(length) > limit:
                return await JSONResponse({"detail": "Request too large"}, 413)(scope, receive, send)

        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise HTTPException(413, "Request too large")
            return message

        await self.app(scope, limited_receive, send)


FORMATS = {
    "PNG": ("image/png", (".png",)),
    "JPEG": ("image/jpeg", (".jpg", ".jpeg")),
    "WEBP": ("image/webp", (".webp",)),
}


# Serialize MuPDF operations inside this API process. The worker renders in a separate process.
_pdf_lock = Lock()
MAX_PAGES = 100


def pdf_info(data: bytes) -> tuple[int, int, int]:
    """Check every page before exposing the file to the browser or thumbnail worker."""
    if not data.rstrip().endswith(b"%%EOF"):
        raise HTTPException(400, "Incomplete PDF")
    try:
        # FastAPI may run several synchronous handlers in threads. Serialize access to MuPDF in this process.
        with _pdf_lock, pymupdf.open(stream=data, filetype="pdf") as pdf:
            if pdf.needs_pass or pdf.xref_get_key(-1, "Encrypt")[0] != "null":
                raise HTTPException(400, "Encrypted PDFs are not supported")
            if pdf.is_repaired or pdf.page_count < 1:
                raise HTTPException(400, "Invalid PDF structure")
            if pdf.page_count > MAX_PAGES:
                raise HTTPException(413, f"PDFs may have at most {MAX_PAGES} pages")
            for index in range(pdf.page_count):
                page = pdf.load_page(index)
                rect = page.rect
                if not all(isfinite(n) and 1 <= n <= 4096 for n in (rect.width, rect.height)):
                    raise HTTPException(413, "PDF page dimensions outside supported range")
                if not index:
                    width, height = ceil(rect.width), ceil(rect.height)
            if pdf.is_repaired:
                raise HTTPException(400, "Invalid PDF structure")
            return width, height, pdf.page_count
    except (RuntimeError, ValueError, IndexError, OverflowError, pymupdf.FileDataError):
        raise HTTPException(400, "Corrupt PDF") from None


def validate_upload(file: UploadFile) -> tuple[Document, bytes]:
    """Read at most one byte past the file limit so an oversized upload cannot look like a valid prefix."""
    name = (file.filename or "").strip()
    if not name or len(name) > 255 or any(c in "/\\" or not c.isprintable() for c in name):
        raise HTTPException(400, "Invalid filename")
    data = file.file.read(settings.max_upload_bytes + 1)
    if not data:
        raise HTTPException(400, "Empty file")
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(413, "File too large")

    page_count = 1
    if data.startswith(b"%PDF-"):
        width, height, page_count = pdf_info(data)
        mime, extensions = "application/pdf", (".pdf",)
    else:
        width, height, mime, extensions = image_info(data)

    declared = (file.content_type or "").partition(";")[0].strip().lower()
    if (PurePath(name).suffix.lower() not in extensions
            or declared not in ("", "application/octet-stream", mime)):
        raise HTTPException(415, "File contents do not match filename or media type")

    doc_id = uuid4()
    return Document(
        id=doc_id,
        original_filename=name,
        object_key=f"documents/{doc_id}/original{extensions[0]}",
        content_type=mime,
        size_bytes=len(data),
        page_count=page_count,
        thumbnail_status="pending" if mime == "application/pdf" else "none",
        width=width,
        height=height,
    ), data


def image_info(data: bytes):
    """Check image structure, then reopen and decode to catch truncated pixel data."""
    try:
        with Image.open(BytesIO(data), formats=tuple(FORMATS)) as image:
            width, height = image.size
            if width * height > settings.max_image_pixels:
                raise HTTPException(413, "Image dimensions too large")
            if image.format not in FORMATS or getattr(image, "is_animated", False):
                raise HTTPException(415, "Only still images are supported")
            mime, extensions = FORMATS[image.format]
            image.verify()

        # verify() consumes the parser. Reopen and fully decode to catch truncated pixels.
        with Image.open(BytesIO(data), formats=tuple(FORMATS)) as image:
            image.load()
            # Quarter turns swap the axes used by the browser when displaying the original.
            if image.getexif().get(274) in (5, 6, 7, 8):
                width, height = height, width
    except Image.DecompressionBombError:
        raise HTTPException(413, "Image dimensions too large") from None
    except UnidentifiedImageError:
        raise HTTPException(415, "Expected a PNG, JPEG, static WebP image or PDF") from None
    except (OSError, SyntaxError, ValueError, EOFError):
        raise HTTPException(400, "Corrupt image") from None

    return width, height, mime, extensions


def remove_pending(db: Session, result: DocumentOut) -> None:
    removed = db.scalar(delete(Document).where(
        Document.id == result.id, Document.status == "pending").returning(Document.id))
    if removed and result.version_number == 1:
        db.execute(delete(DocumentSeries).where(DocumentSeries.id == result.series_id))
    db.commit()


def save_upload(db: Session, file: UploadFile, uid: UUID, series_id: UUID | None = None,
                notes: str | None = None) -> DocumentOut:
    """Reserve an immutable version, write the object outside SQL, then promote it to ready."""
    if series_id is not None:
        # Reject unauthorized revisions before decoding. Recheck when reserving.
        with db.begin():
            require(db, series_id, uid, "owner", "editor")
    doc, data = validate_upload(file)
    if series_id is None:
        doc.series.owner_id = uid
        doc.role = "owner"
    else:
        doc.uploaded_by = uid
        doc.role = require(db, series_id, uid, "owner", "editor")
        doc.revision_notes = notes
        # Reserve monotonically, including uploads still in flight. Release before PUT.
        # Lock this series row only. Accept gaps after failure so later reservations remain valid.
        series = db.get(DocumentSeries, series_id, with_for_update=True)
        if series is None or not db.scalar(select(Document.id).where(
            Document.series_id == series_id, Document.status == "ready"
        ).limit(1)):
            raise HTTPException(404, "Document not found")
        doc.series = series
        doc.version_number = series.next_version
        series.next_version += 1
    # All revisions consume the series owner's budget, even when an editor uploads.
    # NO KEY UPDATE serializes reservations across series without blocking FK checks.
    # At READ COMMITTED the separate SUM sees the previous holder's committed bytes.
    owner_id = doc.series.owner_id
    db.execute(select(User.id).where(User.id == owner_id).with_for_update(key_share=True)).scalar_one()
    used = db.execute(select(func.sum(Document.size_bytes)).join(DocumentSeries)
                      .where(DocumentSeries.owner_id == owner_id)).scalar_one() or 0
    if used + doc.size_bytes > settings.storage_quota_bytes:
        raise HTTPException(409, "Document owner's storage quota exceeded")
    # Pending rows are reservations. Compensation and offline cleanup release
    # the same bytes by deleting the row, with no second counter to repair.
    db.add(doc)
    db.flush()
    # Snapshot values before commit expires ORM attributes. Reading doc afterwards
    # would silently start another transaction during the S3 request.
    result = DocumentOut.model_validate(doc)
    key = doc.object_key
    owner = storage.owner_tag(database_identity(db), key)
    db.commit()

    try:
        etag = storage.put_image(key, data, result.content_type, owner)
    except storage.STORAGE_ERRORS as exc:
        # No automatic PUT retries. A definite refusal cannot have stored our
        # bytes. A timeout or server error may have succeeded, so keep the key.
        status = None
        if isinstance(exc, ClientError):
            status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        if status in (400, 401, 403, 404, 409, 412, 413, 415):
            remove_pending(db, result)
        else:
            logger.warning("Unconfirmed upload for document %s", result.id)
        raise

    # A grant may have changed during storage I/O. Check again before making this revision visible.
    if series_id and role_for(db, series_id, uid, lock=True) not in ("owner", "editor"):
        db.rollback()
        # This request has a confirmed PUT and has never attempted promotion.
        if storage.delete_image(key, etag, owner):
            remove_pending(db, result)
        raise HTTPException(403, "Revision permission changed during upload")

    try:
        doc.status = "ready"
        db.commit()
    except SQLAlchemyError:
        # A commit acknowledgement can be lost. Reset the session, then wait
        # for the original writer before deciding whether compensation is safe.
        db.close()
        with db.begin():
            status = db.scalar(
                select(Document.status)
                .where(Document.id == result.id, Document.object_key == key)
                .with_for_update()
            )
        if status == "ready":
            return result
        if status == "pending" and storage.delete_image(key, etag, owner):
            # Only this request can promote its pending row. If deletion fails
            # the row stays pending for offline reconciliation.
            remove_pending(db, result)
        raise
    return result
