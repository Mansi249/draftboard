"""Serve the library by series and authorize file access by immutable version ID."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request, Response, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from access import accessible
from auth import Current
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
    # Also guard each write for ASGI servers running without lifespan events.
    with guard():
        result = save_upload(db, file, uid)
    if result.content_type == thumbnails.PDF:
        tasks.add_task(thumbnails.enqueue, result.id)
    return result


@router.get("", response_model=list[DocumentOut])
def list_documents(uid: Current, db: Database):
    # Filter before DISTINCT ON. A pending revision must never hide the last readable file.
    # Version numbers follow reservation order even if two uploads finish in reverse order.
    latest = (select(Document.id).where(Document.status == "ready")
              .distinct(Document.series_id).order_by(Document.series_id, Document.version_number.desc()))
    rows = db.execute(accessible(uid).where(Document.id.in_(latest))
                      .order_by(Document.created_at.desc(), Document.id.desc()))
    result = []
    for doc, role in rows:
        doc.role = role
        result.append(doc)
    return result


@router.get("/{series_id}/versions", response_model=list[DocumentOut])
def history(series_id: UUID, uid: Current, db: Database):
    versions = []
    for doc, role in db.execute(accessible(uid).where(Document.series_id == series_id)
                                .order_by(Document.version_number.desc())):
        doc.role = role
        versions.append(doc)
    if not versions:
        raise HTTPException(404, "Document not found")
    return versions


@router.post("/{series_id}/versions", status_code=201)
def upload_version(series_id: UUID, uid: Current, db: Database, tasks: BackgroundTasks,
                   file: Annotated[UploadFile, Depends(single_file)],
                   notes: Annotated[str | None, Form(max_length=2000)] = None) -> DocumentOut:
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
