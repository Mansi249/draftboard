import logging
from io import BytesIO
from pathlib import PurePath
from uuid import uuid4

from botocore.exceptions import ClientError
from fastapi import HTTPException, UploadFile
from PIL import Image, UnidentifiedImageError
from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

import storage
from config import settings
from database import database_identity
from models import Document
from schemas import DocumentOut

logger = logging.getLogger(__name__)


class RequestSizeLimit:
    """Bound POST bodies before multipart parsing, including chunked requests."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http" or scope["method"] != "POST":
            return await self.app(scope, receive, send)

        limit = settings.max_request_bytes
        length = Headers(scope=scope).get("content-length")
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


def validate_image(file: UploadFile) -> tuple[Document, bytes]:
    name = (file.filename or "").strip()
    if not name or len(name) > 255 or any(c in "/\\" or not c.isprintable() for c in name):
        raise HTTPException(400, "Invalid filename")
    data = file.file.read(settings.max_upload_bytes + 1)
    if not data:
        raise HTTPException(400, "Empty file")
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(413, "Image file too large")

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
            if image.getexif().get(274) in (5, 6, 7, 8):
                width, height = height, width
    except Image.DecompressionBombError:
        raise HTTPException(413, "Image dimensions too large") from None
    except UnidentifiedImageError:
        raise HTTPException(415, "Expected a PNG, JPEG or static WebP image") from None
    except (OSError, SyntaxError, ValueError, EOFError):
        raise HTTPException(400, "Corrupt image") from None

    declared = (file.content_type or "").partition(";")[0].strip().lower()
    if (PurePath(name).suffix.lower() not in extensions
            or declared not in ("", "application/octet-stream", mime)):
        raise HTTPException(415, "Image contents do not match filename or media type")

    doc_id = uuid4()
    return Document(
        id=doc_id,
        original_filename=name,
        object_key=f"documents/{doc_id}/original{extensions[0]}",
        content_type=mime,
        size_bytes=len(data),
        width=width,
        height=height,
    ), data


def remove_pending(db: Session, result: DocumentOut) -> None:
    db.execute(delete(Document).where(Document.id == result.id, Document.status == "pending"))
    db.commit()


def save_upload(db: Session, file: UploadFile) -> DocumentOut:
    doc, data = validate_image(file)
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
