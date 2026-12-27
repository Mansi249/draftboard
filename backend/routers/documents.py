"""Serve the library by series and authorize file access by immutable version ID."""

from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Query, Request, Response, UploadFile
from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session, aliased

from access import accessible, require
from auth import Current, usage
import live
import storage
import thumbnails
from config import settings
from database import get_db
from maintenance import guard
from models import Document
from schemas import DocumentOut, ImageURL
from uploads import save_upload

router = APIRouter(prefix="/documents", tags=["Documents"])
# FastAPI caches get_db within one request, so nested access checks share the handler's session.
Database = Annotated[Session, Depends(get_db)]
ready = select(Document).where(Document.status == "ready")


async def single_file(request: Request, file: UploadFile) -> UploadFile:
    """Check the whole multipart form since binding one file can hide duplicate parts."""
    form = await request.form()
    allowed = {"file", "notes"} if "series_id" in request.path_params else {"file"}
    if set(form) - allowed or len(form.multi_items()) != len(form):
        raise HTTPException(400, "Upload exactly one file")
    return file


@router.post("", status_code=201)
def upload_document(uid: Current, db: Database, tasks: BackgroundTasks,
                    file: Annotated[UploadFile, Depends(single_file)]) -> DocumentOut:
    usage(uid, "uploads", settings.uploads_per_minute)
    # Also guard each write for ASGI servers running without lifespan events.
    with guard():
        result = save_upload(db, file, uid)
    if result.content_type == thumbnails.PDF:
        tasks.add_task(thumbnails.enqueue, result.id)
    return result


Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(max_length=120)]


def utc_stamp(stamp: str):
    try:
        when = datetime.fromisoformat(stamp)
        if when.tzinfo == timezone.utc:
            return when
    except ValueError:
        pass
    raise HTTPException(422, "Invalid cursor")


def boundary(after: str):
    """Preserve PostgreSQL microseconds and break timestamp ties with the UUID."""
    try:
        stamp, identifier = after.split("|")
        return utc_stamp(stamp), UUID(identifier)
    except ValueError:
        raise HTTPException(422, "Invalid cursor") from None


def window(rows, response: Response, limit: int, *, history=False):
    # One lookahead row avoids COUNT(*) and a final empty request.
    if len(rows) > limit:
        last = rows[limit - 1]
        response.headers["X-Next-Cursor"] = (str(last.version_number) if history else
            last.created_at.astimezone(timezone.utc).isoformat() + "|" + str(last.id))
    return rows[:limit]


def document_rows(db, query, limit):
    result = []
    for doc, role in db.execute(query.limit(limit + 1)):
        doc.role = role
        result.append(doc)
    return result


@router.get("", response_model=list[DocumentOut])
def list_documents(uid: Current, db: Database, response: Response, limit: Limit = 50, after: Cursor = None):
    # Test for newer ready versions independently of the cursor. Otherwise
    # moving past a series could resurrect an older file on the next page.
    newer = aliased(Document)
    query = accessible(uid).where(~select(newer.id).where(
        newer.series_id == Document.series_id, newer.status == "ready",
        newer.version_number > Document.version_number).exists())
    if after is not None:
        query = query.where(tuple_(Document.created_at, Document.id) < boundary(after))
    query = query.order_by(Document.created_at.desc(), Document.id.desc())
    return window(document_rows(db, query, limit), response, limit)


@router.get("/{series_id}/versions", response_model=list[DocumentOut])
def history(series_id: UUID, uid: Current, db: Database, response: Response, limit: Limit = 50,
            after: Annotated[int | None, Query(gt=0, le=2147483647)] = None):
    query = accessible(uid).where(Document.series_id == series_id)
    if after is not None:
        query = query.where(Document.version_number < after)
    versions = document_rows(db, query.order_by(Document.version_number.desc()), limit)
    if not versions:
        if after is None:
            raise HTTPException(404, "Document not found")
        require(db, series_id, uid)
    return window(versions, response, limit, history=True)


@router.post("/{series_id}/versions", status_code=201)
def upload_version(series_id: UUID, uid: Current, db: Database, tasks: BackgroundTasks,
                   file: Annotated[UploadFile, Depends(single_file)],
                   notes: Annotated[str | None, Form(max_length=2000)] = None) -> DocumentOut:
    usage(uid, "revisions", settings.revisions_per_minute)
    if notes and "\x00" in notes:
        raise HTTPException(422, "Invalid revision notes")
    with guard():
        result = save_upload(db, file, uid, series_id, (notes or "").strip() or None)
    # save_upload has committed. A subscriber can now read the revision from history.
    tasks.add_task(live.publish, series_id, live.VERSION)
    if result.content_type == thumbnails.PDF:
        tasks.add_task(thumbnails.enqueue, result.id)
    return result


# Also used as a dependency by annotations and URL signing. Knowing an old UUID grants no access.
@router.get("/{document_id}", response_model=DocumentOut)
def get_document(document_id: UUID, uid: Current, db: Database) -> Document:
    row = db.execute(accessible(uid).where(Document.id == document_id)).one_or_none()
    if not row:
        raise HTTPException(404, "Document not found")
    doc, role = row
    doc.role = role
    return doc


@router.get("/{document_id}/file-url")
@router.get("/{document_id}/image-url")
def get_image_url(response: Response, doc: Annotated[Document, Depends(get_document)]) -> ImageURL:
    response.headers["Cache-Control"] = "no-store"
    return ImageURL(
        url=storage.image_url(doc.object_key),
        expires_in=settings.download_ttl,
    )


@router.get("/{document_id}/thumbnail-url")
def get_thumbnail_url(response: Response, doc: Annotated[Document, Depends(get_document)]) -> ImageURL:
    if doc.content_type != thumbnails.PDF or doc.thumbnail_status != "ready":
        raise HTTPException(404, "Thumbnail unavailable")
    response.headers["Cache-Control"] = "no-store"
    return ImageURL(url=storage.image_url(thumbnails.thumbnail_key(doc.id)),
                    expires_in=settings.download_ttl)
