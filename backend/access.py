"""Apply series permissions to version reads and recheck grants inside write transactions."""

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import case, or_, select
from sqlalchemy.orm import Session

from models import Document, DocumentSeries, Grant, User


def accessible(uid: UUID | None, *columns, viewers=None):
    """One snapshot of file readiness, ownership and verified grant for reads."""
    query = select(*columns or (Document,)).select_from(Document).join(DocumentSeries)
    if viewers is not None:
        query = query.join(viewers, viewers.c.doc == Document.id)
        uid = viewers.c.uid
    owner = DocumentSeries.owner_id == uid
    # The owner comes from the series itself. Existing grants remain dormant
    # until the recipient proves mailbox control.
    verified = select(User.id).where(User.id == uid, User.email_verified).correlate_except(User).exists()
    role = case((owner, "owner"), else_=Grant.role)
    return (query.add_columns(role)
            .outerjoin(Grant, (Grant.series_id == Document.series_id) & (Grant.user_id == uid))
            .where(Document.status == "ready", DocumentSeries.owner_id.is_not(None),
                   or_(owner, Grant.role.is_not(None) & verified)))


def role_for(db: Session, series_id: UUID, uid: UUID, *, lock=False):
    """Optionally hold a shared lock on the grant until the caller commits or rolls back."""
    owner = db.scalar(select(DocumentSeries.owner_id).where(DocumentSeries.id == series_id))
    if not owner:
        return None
    if owner == uid:
        return "owner"
    query = select(Grant.role).join(User).where(Grant.series_id == series_id,
                                           Grant.user_id == uid, User.email_verified)
    # Concurrent reviewers can read the same grant. An update or revocation must
    # wait for a protected write, or take effect before this query sees the row.
    return db.scalar(query.with_for_update(read=True, of=Grant) if lock else query)


def require(db: Session, series_id: UUID, uid: UUID, *roles: str):
    """Hide inaccessible series with 404 and use 403 for an insufficient known role."""
    role = role_for(db, series_id, uid, lock=bool(roles))
    if not role:
        raise HTTPException(404, "Document not found")
    if roles and role not in roles:
        raise HTTPException(403, "This action is unavailable for your role")
    return role
