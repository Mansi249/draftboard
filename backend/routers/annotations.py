"""Keep threads anchored to the version and page on which the reviewer drew them."""

from datetime import timezone
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response
from sqlalchemy import select, tuple_
from sqlalchemy.orm import selectinload

import live
from auth import Current, usage
from config import settings
from access import require
from models import Annotation, Document, Reply
from routers.documents import Cursor, Database, Limit, boundary, get_document, ready, utc_stamp, window
from schemas import AnnotationCreate, AnnotationOut, ReplyCreate, Resolution

router = APIRouter(prefix="/documents/{document_id}/annotations", tags=["Annotations"])
ReadyDocument = Annotated[Document, Depends(get_document)]


@router.post("", status_code=201)
def create_annotation(uid: Current, document_id: UUID, body: AnnotationCreate,
                      db: Database, tasks: BackgroundTasks) -> AnnotationOut:
    usage(uid, "annotations", settings.annotations_per_minute)
    # Keep the document ready through the insert while allowing concurrent annotators.
    doc = db.scalar(ready.where(Document.id == document_id).with_for_update(read=True))
    if doc is None:
        raise HTTPException(404, "Document not found")

    require(db, doc.series_id, uid, "owner", "editor", "reviewer")
    check_page(doc, body.page)
    annotation = Annotation(author_id=uid, document_id=doc.id, **body.model_dump())
    db.add(annotation)
    db.flush()
    result = AnnotationOut.model_validate(annotation)
    db.commit()
    tasks.add_task(live.publish, document_id, live.CREATED, body.page)
    return result


def check_page(doc: Document, page: int):
    if not 1 <= page <= doc.page_count:
        raise HTTPException(422, "Page outside document")


@router.get("", response_model=list[AnnotationOut])
def list_annotations(doc: ReadyDocument, db: Database, response: Response, page: int = 1,
                     limit: Limit = 100, after: Cursor = None):
    check_page(doc, page)
    query = (
        # Batch replies for the page so serialization doesn't issue one query per thread.
        select(Annotation).options(selectinload(Annotation.replies))
        .where(Annotation.document_id == doc.id, Annotation.page == page)
        .order_by(Annotation.created_at, Annotation.id)
    )
    # Ascending traversal needs an upper bound or a busy discussion can
    # keep extending the same fetch. Later additions arrive via reconciliation.
    ceiling = None
    if after is not None:
        position, _, stamp = after.rpartition("~")
        ceiling = utc_stamp(stamp)
        query = query.where(tuple_(Annotation.created_at, Annotation.id) > boundary(position),
                            Annotation.created_at <= ceiling)
    rows = db.scalars(query.limit(limit + 1)).all()
    result = window(rows, response, limit)
    if len(rows) > limit:
        if ceiling is None:
            # One indexed seek only for a multi-batch page, never a full count.
            ceiling = db.scalar(select(Annotation.created_at).where(
                Annotation.document_id == doc.id, Annotation.page == page
            ).order_by(Annotation.created_at.desc()).limit(1)) or result[-1].created_at
        response.headers["X-Next-Cursor"] += "~" + ceiling.astimezone(timezone.utc).isoformat()
    return result


def lock_thread(db: Database, doc: Document, page: int, annotation_id: UUID) -> Annotation:
    """Serialize replies, state transitions and deletion on the same parent row."""
    check_page(doc, page)
    note = db.scalar(select(Annotation).where(
        Annotation.document_id == doc.id, Annotation.id == annotation_id, Annotation.page == page
    ).with_for_update())
    if note is None:
        raise HTTPException(404, "Annotation not found")
    return note


def save_thread(db: Database, note: Annotation, tasks: BackgroundTasks) -> AnnotationOut:
    """Materialize the response and commit before scheduling a page refresh hint."""
    db.flush()
    result = AnnotationOut.model_validate(note)
    db.commit()
    tasks.add_task(live.publish, result.document_id, live.UPDATED, result.page)
    return result


@router.post("/{annotation_id}/replies", status_code=201)
def reply(uid: Current, annotation_id: UUID, body: ReplyCreate, doc: ReadyDocument,
          db: Database, tasks: BackgroundTasks, page: int = 1) -> AnnotationOut:
    usage(uid, "replies", settings.replies_per_minute)
    note = lock_thread(db, doc, page, annotation_id)
    role = require(db, doc.series_id, uid, "owner", "editor", "reviewer")
    if (body.reference_id is None) != (body.reference_page is None):
        raise HTTPException(422, "Choose both version and page")
    # A correction may point to another revision in this series. Its original rectangle stays put.
    if body.reference_id:
        target = db.scalar(ready.where(Document.id == body.reference_id, Document.series_id == doc.series_id))
        if not target:
            raise HTTPException(404, "Version unavailable")
        check_page(target, body.reference_page)
    if body.submit:
        if role not in ("owner", "editor") and note.author_id != uid:
            raise HTTPException(403, "Only an author or editor can submit a correction")
        if not body.reference_id:
            raise HTTPException(422, "Reference the corrected version and page")
        if note.resolved or note.awaiting_review:
            raise HTTPException(409, "Only open discussions accept corrections")
        note.awaiting_review = True
    db.add(Reply(annotation_id=note.id, author_id=uid, **body.model_dump(exclude={"submit"})))
    return save_thread(db, note, tasks)


@router.patch("/{annotation_id}")
def resolve(uid: Current, annotation_id: UUID, body: Resolution, doc: ReadyDocument,
            db: Database, tasks: BackgroundTasks, page: int = 1) -> AnnotationOut:
    note = lock_thread(db, doc, page, annotation_id)
    require(db, doc.series_id, uid, "owner", "reviewer")
    # Compare under the lock so two reviewers acting on the same snapshot can detect a stale decision.
    state = "resolved" if note.resolved else "awaiting" if note.awaiting_review else "open"
    if body.expected is not None and body.expected != state:
        raise HTTPException(409, "Discussion changed. Check its latest state and try again.")
    note.awaiting_review = False
    note.resolved = body.resolved
    return save_thread(db, note, tasks)


@router.delete("/{annotation_id}", status_code=204)
def delete_annotation(uid: Current, annotation_id: UUID, doc: ReadyDocument,
                      db: Database, tasks: BackgroundTasks, page: int = 1) -> Response:
    note = lock_thread(db, doc, page, annotation_id)
    role = require(db, doc.series_id, uid, "owner", "editor", "reviewer")
    if role != "owner" and uid != note.author_id:
        raise HTTPException(403, "Only the author or owner can delete an annotation")
    if note.replies:
        raise HTTPException(409, "Discussions with replies cannot be deleted. Resolve instead.")
    document_id = doc.id
    db.delete(note)
    db.commit()
    tasks.add_task(live.publish, document_id, live.DELETED, page)
    return Response(status_code=204)
