"""Offline reconciliation. Inspection is the default. Run from the backend directory."""

import argparse
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
from uuid import UUID

from botocore.exceptions import ClientError
from fastapi import HTTPException, UploadFile
from sqlalchemy import or_, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import database
import storage
from config import settings
from maintenance import MaintenanceBusy, guard
from models import Document, DocumentSeries, Grant, User
from uploads import validate_upload


class UnsafeState(RuntimeError):
    pass


@dataclass(frozen=True)
class Finding:
    action: str
    key: str
    doc_id: UUID | None
    etag: str = ""


def key_id(key: str) -> UUID | None:
    parts = key.split("/")
    if len(parts) != 3 or parts[0] != "documents" or parts[2] not in (
        "original.png", "original.jpg", "original.webp", "original.pdf"
    ):
        return None
    try:
        identifier = UUID(parts[1])
    except ValueError:
        return None
    return identifier if identifier.version == 4 and str(identifier) == parts[1] else None


def head(key):
    try:
        return storage.s3_client().head_object(Bucket=settings.s3_bucket, Key=key)
    except ClientError as exc:
        if exc.response["Error"]["Code"] in ("404", "NoSuchKey"):
            return None
        raise


def verified_bytes(key, info, identity):
    """Require matching ownership, length and digest before trusting a storage-only observation."""
    metadata = info["Metadata"]
    if (metadata.get("review-owner") != storage.owner_tag(identity, key)
            or not 0 < info["ContentLength"] <= settings.max_upload_bytes):
        return None
    response = storage.s3_client().get_object(
        Bucket=settings.s3_bucket, Key=key, IfMatch=info["ETag"]
    )
    with response["Body"] as stream:
        data = stream.read(settings.max_upload_bytes + 1)
    if len(data) != info["ContentLength"] or sha256(data).hexdigest() != metadata.get("review-sha256"):
        return None
    return data


def matches(doc, info, data):
    if info["ContentType"] != doc.content_type or len(data) != doc.size_bytes:
        return False
    try:
        image, _ = validate_upload(UploadFile(BytesIO(data), filename=doc.original_filename))
    except HTTPException:
        return False
    return (image.width, image.height, image.content_type, image.page_count) == (
        doc.width, doc.height, doc.content_type, doc.page_count
    )


def inspect_uploads(db, identity, cutoff):
    """Compare both inventories so missing files and unreferenced objects are visible together."""
    s3 = storage.s3_client()
    # Recheck revision rights without a separate query for every pending row.
    editor = select(Grant.series_id).join(User).where(
        Grant.series_id == Document.series_id, Grant.user_id == Document.uploaded_by,
        Grant.role == "editor", User.email_verified
    ).exists()
    revoked = (Document.uploaded_by.is_not(None) & (Document.version_number > 1)
               & ~Document.series.has(DocumentSeries.owner_id == Document.uploaded_by) & ~editor)
    rows = db.execute(select(Document, Document.annotations.any() | revoked))
    by_key = {doc.object_key: (doc, protected) for doc, protected in rows}
    by_id = {doc.id for doc, _ in by_key.values()}
    pages = s3.get_paginator("list_objects_v2").paginate(Bucket=settings.s3_bucket, Prefix="documents/")
    objects = {obj["Key"] for page in pages for obj in page.get("Contents", [])}
    # All service reads must succeed before any changes are started.
    for key in sorted(objects | by_key.keys()):
        doc, protected = by_key.get(key, (None, False))
        identifier = key_id(key)
        if doc and doc.status == "ready":
            if key not in objects:
                yield Finding("missing-ready", key, doc.id)
            continue
        if not identifier or (doc and doc.id != identifier) or (not doc and identifier in by_id):
            yield Finding("unrecognized", key, doc.id if doc else None)
            continue
        if doc and (doc.status != "pending" or doc.created_at >= cutoff or protected):
            yield Finding("protected", key, identifier)
            continue

        info = head(key)
        if (info is not None) != (key in objects):
            raise UnsafeState("Object listing changed during inspection")
        if info is None:
            yield Finding("remove-pending", key, identifier)
        elif info["LastModified"] >= cutoff:
            yield Finding("recent", key, identifier)
        else:
            data = verified_bytes(key, info, identity)
            if data is None or (doc and not matches(doc, info, data)):
                yield Finding("uncertain", key, identifier)
            else:
                yield Finding("promote" if doc else "remove-orphan", key, identifier, info["ETag"])


def apply_finding(db, finding, identity, cutoff):
    """Recheck each proposed action against current state before changing either store."""
    key = finding.key
    if finding.action == "remove-orphan":
        # Recheck both references just before the conditional delete. A failure
        # here or while reading storage aborts the run without guessing ownership.
        owned = db.scalar(select(Document.id).where(
            or_(Document.id == finding.doc_id, Document.object_key == key)
        ))
        info = head(key)
        if (owned is not None or not info or info["LastModified"] >= cutoff
                or not storage.delete_image(key, finding.etag, storage.owner_tag(identity, key))):
            raise UnsafeState("Orphan changed or became referenced")
    elif finding.action in ("promote", "remove-pending"):
        doc = db.get(Document, finding.doc_id, populate_existing=True)
        if (not doc or doc.object_key != key or doc.status != "pending"
                or doc.created_at >= cutoff or doc.annotations):
            raise UnsafeState("Pending record changed")
        info = head(key)
        if finding.action == "promote":
            if (not info or info["ETag"] != finding.etag or info["LastModified"] >= cutoff
                    or info["Metadata"].get("review-owner") != storage.owner_tag(identity, key)):
                raise UnsafeState("Pending object changed")
            doc.status = "ready"
        elif info is None:
            if doc.version_number == 1:
                db.delete(doc.series)
            db.delete(doc)
        else:
            raise UnsafeState("Pending object appeared during inspection")


def stale_before():
    return datetime.now(timezone.utc) - timedelta(seconds=settings.upload_grace_seconds)


def reconcile(*, apply=False):
    """Use exclusive maintenance access for writes. Dry runs are advisory snapshots."""
    lock = guard(exclusive=True) if apply else nullcontext()
    with lock, Session(database.engine) as db, db.begin():
        if apply:
            # Offline only. Freeze references and reject competing database writers.
            db.execute(text("LOCK TABLE documents, annotations, document_grants, document_series "
                            "IN SHARE ROW EXCLUSIVE MODE NOWAIT"))
        identity = database.database_identity(db)
        cutoff = stale_before()
        findings = list(inspect_uploads(db, identity, cutoff))
        storage.s3_client().head_bucket(Bucket=settings.s3_bucket)
        if apply:
            # Missing ready data can indicate a wrong bucket. Stop the entire run before destructive work.
            if any(item.action == "missing-ready" for item in findings):
                raise UnsafeState("Missing ready object. Check database and bucket pairing")
            for item in findings:
                apply_finding(db, item, identity, cutoff)
        return findings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Inspect only (default)")
    mode.add_argument("--apply", action="store_true", help="Apply verified actions with the backend stopped")
    args = parser.parse_args()
    try:
        findings = reconcile(apply=args.apply)
    except MaintenanceBusy:
        parser.exit(1, "Refused. Stop all backend processes and check the maintenance lock.\n")
    except UnsafeState as exc:
        parser.exit(1, f"Stopped. {exc}. Inspect again with --dry-run.\n")
    except (SQLAlchemyError, *storage.STORAGE_ERRORS) as exc:
        parser.exit(1, f"Stopped ({type(exc).__name__}). Outcome may be partial. Run --dry-run again.\n")
    print("Applied verified actions" if args.apply else "Dry run", f"({len(findings)} findings)")
    for item in findings:
        print(item.action, repr(item.key))


if __name__ == "__main__":
    main()
