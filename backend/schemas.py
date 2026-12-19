from datetime import datetime
from typing import Annotated, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    original_filename: str
    content_type: str
    size_bytes: int
    width: int
    height: int
    created_at: datetime


class ImageURL(BaseModel):
    url: str
    expires_in: int


Origin = Annotated[float, Field(ge=0, lt=1)]
Extent = Annotated[float, Field(gt=0, le=1)]


def fit_extent(start: float, length: float, axis: str) -> float:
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


class AnnotationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    document_id: UUID
    x: float
    y: float
    width: float
    height: float
    comment: str
    created_at: datetime
