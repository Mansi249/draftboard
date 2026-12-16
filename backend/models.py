from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger, CheckConstraint, DateTime, Double, ForeignKey, Index, String, Text,
    UniqueConstraint, func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("object_key", name="uq_documents_object_key"),
        CheckConstraint("size_bytes > 0", name="ck_documents_size"),
        CheckConstraint("width > 0 AND height > 0", name="ck_documents_dimensions"),
        CheckConstraint("status IN ('pending', 'ready')", name="ck_documents_status"),
        Index("ix_documents_status_created_id", "status", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    original_filename: Mapped[str] = mapped_column(String(255))
    object_key: Mapped[str] = mapped_column(String(512))
    content_type: Mapped[str] = mapped_column(String(100))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    width: Mapped[int]
    height: Mapped[int]
    status: Mapped[str] = mapped_column(String(16), server_default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    annotations: Mapped[list["Annotation"]] = relationship(
        back_populates="document", passive_deletes=True, cascade="all, delete-orphan"
    )


class Annotation(Base):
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
        Index("ix_annotations_document_created_id", "document_id", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    document_id: Mapped[UUID] = mapped_column(
        ForeignKey("documents.id", name="fk_annotations_document", ondelete="CASCADE")
    )
    x: Mapped[float] = mapped_column(Double)
    y: Mapped[float] = mapped_column(Double)
    width: Mapped[float] = mapped_column(Double)
    height: Mapped[float] = mapped_column(Double)
    comment: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    document: Mapped[Document] = relationship(back_populates="annotations")
