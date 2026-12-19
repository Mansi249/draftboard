from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

import storage
from config import settings
from database import get_db
from maintenance import guard
from models import Document
from schemas import DocumentOut, ImageURL
from uploads import save_upload

router = APIRouter(prefix="/documents", tags=["Documents"])
Database = Annotated[Session, Depends(get_db)]
ready = select(Document).where(Document.status == "ready")


async def single_image(request: Request, file: UploadFile) -> UploadFile:
    # FastAPI already parsed the form. Reject extra fields and duplicate files.
    if len((await request.form()).multi_items()) != 1:
        raise HTTPException(400, "Upload exactly one file")
    return file


@router.post("", status_code=201)
def upload_document(db: Database, file: Annotated[UploadFile, Depends(single_image)]) -> DocumentOut:
    # Also guard each write for ASGI servers running without lifespan events.
    with guard():
        return save_upload(db, file)


@router.get("", response_model=list[DocumentOut])
def list_documents(db: Database):
    return db.scalars(ready.order_by(Document.created_at.desc(), Document.id.desc())).all()


@router.get("/{document_id}", response_model=DocumentOut)
def get_document(document_id: UUID, db: Database) -> Document:
    doc = db.scalar(ready.where(Document.id == document_id))
    if doc is None:
        raise HTTPException(404, "Document not found")
    return doc


@router.get("/{document_id}/image-url")
def get_image_url(response: Response, doc: Annotated[Document, Depends(get_document)]) -> ImageURL:
    response.headers["Cache-Control"] = "no-store"
    return ImageURL(
        url=storage.image_url(doc.object_key),
        expires_in=settings.s3_presigned_url_ttl,
    )
