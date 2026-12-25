"""Define the HTTP boundary separately from storage records and ORM relationships."""

from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Author(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    name: str


# Expose public metadata without disclosing bucket keys or the uploader's private account data.
class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    role: str
    revision_notes: str | None
    series_id: UUID
    version_number: int
    original_filename: str
    content_type: str
    size_bytes: int
    page_count: int
    thumbnail_status: str
    width: int
    height: int
    created_at: datetime


class ImageURL(BaseModel):
    url: str
    expires_in: int


Origin = Annotated[float, Field(ge=0, lt=1)]
Extent = Annotated[float, Field(gt=0, le=1)]


def fit_extent(start: float, length: float, axis: str) -> float:
    """Trim floating-point overshoot at the far edge while rejecting out-of-bounds rectangles."""
    # Only correct roundoff at the far edge. Persist a value that also passes
    # PostgreSQL's exact upper-bound check.
    end = start + length
    if end > 1 + 1e-12:
        raise ValueError(f"{axis} exceeds the image boundary")
    return 1 - start if end > 1 else length


class AnnotationCreate(BaseModel):
    model_config = ConfigDict(
        strict=True,
        allow_inf_nan=False,
        extra="forbid",
        str_strip_whitespace=True,
        json_schema_extra={"examples": [
            {"x": 0.2, "y": 0.15, "width": 0.4, "height": 0.1, "comment": "Align the heading"}
        ]},
    )

    page: int = Field(default=1, ge=1)
    x: Origin
    y: Origin
    width: Extent
    height: Extent
    comment: str = Field(min_length=1, max_length=2000)

    @field_validator("comment")
    @classmethod
    def reject_null_byte(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Comments cannot contain a null byte")
        return value

    @model_validator(mode="after")
    def check_bounds(self) -> Self:
        self.width = fit_extent(self.x, self.width, "x + width")
        self.height = fit_extent(self.y, self.height, "y + height")
        return self


# The authenticated session supplies authorship. A reference identifies a separate correction target.
class ReplyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    reference_id: UUID | None = None
    reference_page: int | None = Field(default=None, ge=1, strict=True)
    submit: bool = Field(default=False, strict=True)
    comment: str = Field(min_length=1, max_length=2000)

    @field_validator("comment")
    @classmethod
    def reject_null_byte(cls, value: str) -> str:
        return AnnotationCreate.reject_null_byte(value)


class ReplyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    reviewer_id: UUID | None
    reference_id: UUID | None
    reference_page: int | None
    author: Author | None
    comment: str
    created_at: datetime


class Resolution(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    resolved: bool
    expected: Literal["open", "resolved", "awaiting"] | None = None


class AnnotationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    resolved: bool
    awaiting_review: bool
    author: Author | None
    replies: list[ReplyOut]
    id: UUID
    document_id: UUID
    page: int
    x: float
    y: float
    width: float
    height: float
    comment: str
    created_at: datetime
