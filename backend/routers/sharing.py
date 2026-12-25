"""Manage grants at series scope so the same policy covers historical and future revisions."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from access import require
from auth import Current, DB, Identity
from models import DocumentSeries, Grant, User

router = APIRouter(prefix="/documents/{series_id}/collaborators", tags=["Sharing"])


class Share(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    email: str = Field(min_length=1, max_length=254, pattern=r"^[^\x00]+$")
    role: Literal["viewer", "reviewer", "editor"]


class Member(Identity):
    email: str | None
    role: str


@router.get("")
def members(series_id: UUID, uid: Current, db: DB) -> list[Member]:
    requester = require(db, series_id, uid)
    owner = db.get(DocumentSeries, series_id).owner_id
    rows = db.execute(select(User.id, User.name, User.email, Grant.role).outerjoin(
        Grant, (Grant.user_id == User.id) & (Grant.series_id == series_id)
    ).where((User.id == owner) | Grant.role.is_not(None)).order_by(User.name, User.id))
    return [Member(id=user_id, name=name, email=email if requester == "owner" else None,
                   role=role or "owner") for user_id, name, email, role in rows]


@router.put("", status_code=204)
def share(series_id: UUID, uid: Current, body: Share, db: DB):
    require(db, series_id, uid, "owner")
    target = db.scalar(select(User.id).where(User.email == body.email.lower(), User.email_verified))
    if not target:
        raise HTTPException(404, "No verified account for that email")
    if target == uid:
        raise HTTPException(409, "The owner role is fixed")
    # Let the composite unique key arbitrate concurrent shares without a read-then-insert race.
    db.execute(insert(Grant).values(series_id=series_id, user_id=target, role=body.role)
               .on_conflict_do_update(index_elements=["series_id", "user_id"], set_={"role": body.role}))
    db.commit()


@router.delete("/{user_id}", status_code=204)
def revoke(series_id: UUID, user_id: UUID, uid: Current, db: DB):
    require(db, series_id, uid, "owner")
    if not db.scalar(delete(Grant).where(Grant.series_id == series_id, Grant.user_id == user_id)
                     .returning(Grant.user_id)):
        raise HTTPException(404, "Collaborator not found")
    db.commit()
