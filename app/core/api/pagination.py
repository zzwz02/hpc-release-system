"""Standard limit/offset pagination parameters and metadata helpers."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class PageParams(BaseModel):
    limit: int = Field(default=50, ge=1, le=500)
    offset: int = Field(default=0, ge=0)


class PageMeta(BaseModel):
    total: int
    limit: int
    offset: int
    has_more: bool


def page_meta(total: int, params: PageParams) -> PageMeta:
    return PageMeta(
        total=total,
        limit=params.limit,
        offset=params.offset,
        has_more=(params.offset + params.limit) < total,
    )


def paginate_slice(items: Sequence[T], params: PageParams) -> tuple[list[T], PageMeta]:
    total = len(items)
    sliced = list(items[params.offset : params.offset + params.limit])
    return sliced, page_meta(total, params)
