"""Map durable review data. Alembic uses Base.metadata as its schema comparison target."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger, CheckConstraint, DateTime, Double, ForeignKey, Index, String, Text,
    UniqueConstraint, func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class User(Base):
    """Keep authorship stable across sessions. Only login explicitly loads the password hash."""
    __tablename__ = "users"
    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    email: Mapped[str] = mapped_column(String(254), unique=True)
    name: Mapped[str] = mapped_column(String(60))
    email_verified: Mapped[bool] = mapped_column(server_default="false")
    password_hash: Mapped[str] = mapped_column(Text, deferred=True)


class Grant(Base):
    """One role per recipient and series applies to both historical and future versions."""
    __tablename__ = "document_grants"
    __table_args__ = (CheckConstraint("role IN ('editor','reviewer','viewer')", name="ck_grants_role"),)
    series_id: Mapped[UUID] = mapped_column(ForeignKey("document_series.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), primary_key=True, index=True)
    role: Mapped[str] = mapped_column(String(10))


class DocumentSeries(Base):
    """Hold ownership and the next number to reserve, including uploads still in flight."""
    __tablename__ = "document_series"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    owner_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"), index=True)
    next_version: Mapped[int] = mapped_column(server_default="2")


class Document(Base):
    """One file version. Existing file, annotation and task IDs stay stable."""
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("object_key", name="uq_documents_object_key"),
        # The unique pair also protects against writers that bypass the allocation lock.
        UniqueConstraint("series_id", "version_number", name="uq_documents_version"),
        CheckConstraint("version_number > 0", name="ck_documents_version"),
        CheckConstraint("size_bytes > 0", name="ck_documents_size"),
        CheckConstraint("width > 0 AND height > 0", name="ck_documents_dimensions"),
        CheckConstraint("status IN ('pending', 'ready')", name="ck_documents_status"),
        CheckConstraint("page_count >= 1 AND (content_type = 'application/pdf' OR page_count = 1)",
                        name="ck_documents_pages"),
        CheckConstraint("thumbnail_status IN ('none','pending','processing','ready','failed')",
                        name="ck_documents_thumbnail"),
        Index("ix_documents_status_created_id", "status", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    series_id: Mapped[UUID] = mapped_column(ForeignKey("document_series.id"))
    series: Mapped[DocumentSeries] = relationship()
    uploaded_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    revision_notes: Mapped[str | None] = mapped_column(String(2000))
    version_number: Mapped[int] = mapped_column(server_default="1")
    original_filename: Mapped[str] = mapped_column(String(255))
    object_key: Mapped[str] = mapped_column(String(512))
    content_type: Mapped[str] = mapped_column(String(100))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    width: Mapped[int]
    height: Mapped[int]
    page_count: Mapped[int] = mapped_column(server_default="1")
    thumbnail_status: Mapped[str] = mapped_column(String(16), server_default="none")
    thumbnail_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(16), server_default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    annotations: Mapped[list["Annotation"]] = relationship(
        back_populates="document", passive_deletes=True, cascade="all, delete-orphan"
    )


    def __init__(self, **values):
        """Give a new series its first file UUID so pre-versioning bookmarks still work."""
        if "series_id" not in values and "series" not in values:
            values["series"] = DocumentSeries(id=values.setdefault("id", uuid4()))
        super().__init__(**values)


class Annotation(Base):
    """Anchor a discussion to one version and one page using fractions of that page."""
    __tablename__ = "annotations"
    __table_args__ = (
        CheckConstraint("x >= 0 AND x < 1 AND y >= 0 AND y < 1", name="ck_annotations_origin"),
        CheckConstraint(
            "width > 0 AND width <= 1 AND height > 0 AND height <= 1",
            name="ck_annotations_dimensions",
        ),
        CheckConstraint("x + width <= 1 AND y + height <= 1", name="ck_annotations_bounds"),
        CheckConstraint(
            "char_length(comment) <= 2000 AND comment ~ '[^[:space:]]'",
            name="ck_annotations_comment",
        ),
        CheckConstraint("page >= 1", name="ck_annotations_page"),
        # Both flags false means open. The fourth combination would make filters ambiguous.
        CheckConstraint("NOT (resolved AND awaiting_review)", name="ck_review_state"),
        Index("ix_annotations_page", "document_id", "page", "created_at", "id"),
        Index("ix_annotations_document_created_id", "document_id", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    document_id: Mapped[UUID] = mapped_column(
        ForeignKey("documents.id", name="fk_annotations_document", ondelete="CASCADE")
    )
    page: Mapped[int] = mapped_column(server_default="1")
    x: Mapped[float] = mapped_column(Double)
    y: Mapped[float] = mapped_column(Double)
    width: Mapped[float] = mapped_column(Double)
    height: Mapped[float] = mapped_column(Double)
    comment: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    document: Mapped[Document] = relationship(back_populates="annotations")
    awaiting_review: Mapped[bool] = mapped_column(server_default="false")
    author_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    author: Mapped[User | None] = relationship(lazy="selectin")
    resolved: Mapped[bool] = mapped_column(server_default="false")
    # Leave deletion to the restrictive foreign key. Nulling or cascading replies
    # here would discard the thread even when a caller bypasses the HTTP check.
    replies: Mapped[list["Reply"]] = relationship(
        passive_deletes="all", order_by="Reply.created_at, Reply.id"
    )


class Reply(Base):
    """Keep a reply in its original thread even when it points at a corrected file."""
    __tablename__ = "annotation_replies"
    __table_args__ = (
        CheckConstraint("char_length(comment) <= 2000 AND comment ~ '[^[:space:]]'",
                        name="ck_replies_comment"),
        # Legacy UUIDs were self-reported. Keep them separate from authenticated identities.
        CheckConstraint("(author_id IS NULL) <> (reviewer_id IS NULL)", name="ck_reply_identity"),
        CheckConstraint("(reference_id IS NULL) = (reference_page IS NULL) AND reference_page > 0", name="ck_reply_reference"),
        Index("ix_replies_thread", "annotation_id", "created_at", "id"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    annotation_id: Mapped[UUID] = mapped_column(ForeignKey("annotations.id", ondelete="RESTRICT"))
    reviewer_id: Mapped[UUID | None]
    author_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    author: Mapped[User | None] = relationship(lazy="selectin")
    reference_id: Mapped[UUID | None] = mapped_column(ForeignKey("documents.id"))
    reference_page: Mapped[int | None]
    comment: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
