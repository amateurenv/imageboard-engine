"""проверка границ и подписи cursor поиска"""

import pytest
from fastapi import HTTPException

from app.core.search_cursor import (
    SearchPosition,
    decode_search_cursor,
    encode_search_cursor,
    search_fingerprint,
)


def test_search_cursor_is_bound_and_signed() -> None:
    key = b"test key"
    fingerprint = search_fingerprint("ежик", "global", "", "", "comments")
    position = SearchPosition(tier=2, rank=12345, item_id=42, seen=20)
    cursor = encode_search_cursor(position, fingerprint, key)
    assert decode_search_cursor(cursor, fingerprint, key) == position
    other = search_fingerprint("ежик", "global", "", "", "threads")
    for bad_cursor, bad_fingerprint, bad_key in (
        (cursor, other, key),
        (cursor, fingerprint, b"other key"),
        (cursor[:-2] + "!!", fingerprint, key),
        ("a" * 1025, fingerprint, key),
    ):
        with pytest.raises(HTTPException) as exc:
            decode_search_cursor(bad_cursor, bad_fingerprint, bad_key)
        assert exc.value.status_code == 422


@pytest.mark.parametrize("seen", [0, 1000, -1])
def test_search_cursor_rejects_invalid_depth(seen: int) -> None:
    position = SearchPosition(tier=2, rank=0, item_id=42, seen=seen)
    cursor = encode_search_cursor(position, "scope", b"key")
    with pytest.raises(HTTPException):
        decode_search_cursor(cursor, "scope", b"key")
