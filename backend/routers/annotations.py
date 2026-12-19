from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import delete, select

from models import Annotation, Document
from routers.documents import Database, get_document, ready
from schemas import AnnotationCreate, AnnotationOut

router = APIRouter(prefix="/documents/{document_id}/annotations", tags=["Annotations"])
ReadyDocument = Annotated[Document, Depends(get_document)]


@router.post("", status_code=201)
def create_annotation(document_id: UUID, body: AnnotationCreate, db: Database) -> AnnotationOut:
    # Keep the document ready through the insert while allowing concurrent annotators.
    doc = db.scalar(ready.where(Document.id == document_id).with_for_update(read=True))
    if doc is None:
        raise HTTPException(404, "Document not found")

    annotation = Annotation(document_id=doc.id, **body.model_dump())
    db.add(annotation)
    db.flush()
    result = AnnotationOut.model_validate(annotation)
    db.commit()
    return result


@router.get("", response_model=list[AnnotationOut])
def list_annotations(doc: ReadyDocument, db: Database):
    return db.scalars(
        select(Annotation)
        .where(Annotation.document_id == doc.id)
        .order_by(Annotation.created_at, Annotation.id)
    ).all()


@router.delete("/{annotation_id}", status_code=204)
def delete_annotation(annotation_id: UUID, doc: ReadyDocument, db: Database) -> Response:
    removed = db.scalar(
        delete(Annotation)
        .where(Annotation.document_id == doc.id, Annotation.id == annotation_id)
        .returning(Annotation.id)
    )
    if removed is None:
        raise HTTPException(404, "Annotation not found")
    db.commit()
    return Response(status_code=204)
