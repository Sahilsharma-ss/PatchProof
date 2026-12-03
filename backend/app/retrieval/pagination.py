from __future__ import annotations

from typing import Sequence

from .schemas import PageInfo


def make_page(rows_fetched: Sequence, limit: int, offset: int, total: int | None = None):
    """
    `rows_fetched` was queried with LIMIT limit+1: the extra row only tells us there is another page.
    Returns (rows to return, PageInfo).
    """
    has_more = len(rows_fetched) > limit
    rows = list(rows_fetched[:limit])
    return rows, PageInfo(limit=limit, offset=offset, returned=len(rows), has_more=has_more, total=total)
