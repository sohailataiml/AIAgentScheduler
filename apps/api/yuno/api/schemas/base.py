"""Shared API model conventions."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel


class ApiModel(BaseModel):
    """camelCase on the wire, snake_case in Python, unknown fields rejected."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        extra="forbid",
        str_strip_whitespace=True,
        from_attributes=True,
    )


class Page[ItemT](ApiModel):
    """Offset pagination envelope used by every list endpoint."""

    items: list[ItemT]
    total: int = Field(ge=0, description="Total rows matching the filter.")
    limit: int = Field(ge=1, le=200)
    offset: int = Field(ge=0)


__all__ = ["ApiModel", "Page"]
