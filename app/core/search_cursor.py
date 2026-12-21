"""подписанный cursor поиска с привязкой к параметрам выдачи"""

import base64
import binascii
import hashlib
import hmac
import json
from dataclasses import dataclass

from fastapi import HTTPException

MAX_SEARCH_CURSOR_LENGTH = 1024
MAX_SEARCH_RESULTS = 1000


@dataclass(frozen=True, slots=True)
class SearchPosition:
    tier: int
    rank: int
    item_id: int
    seen: int


def search_fingerprint(query: str, scope: str, board_type: str, board: str, kind: str) -> str:
    """привязать позицию к нормализованному запросу и категории"""

    value = json.dumps(
        [1, query, scope, board_type, board, kind, "tier_rank_id_desc"],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(value).hexdigest()


def encode_search_cursor(position: SearchPosition, fingerprint: str, key: bytes) -> str:
    """подписать все поля, включая число уже выданных результатов"""

    payload = json.dumps(
        [1, fingerprint, position.tier, position.rank, position.item_id, position.seen],
        separators=(",", ":"),
    ).encode("utf-8")
    signature = hmac.digest(key, payload, "sha256")
    return base64.urlsafe_b64encode(payload + signature).rstrip(b"=").decode("ascii")


def decode_search_cursor(value: str, fingerprint: str, key: bytes) -> SearchPosition:
    """отвергнуть повреждённый cursor и позицию другого запроса"""

    try:
        if not value or len(value) > MAX_SEARCH_CURSOR_LENGTH:
            raise ValueError
        encoded = value.encode("ascii")
        raw = base64.b64decode(encoded + b"=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
        if len(raw) <= 32:
            raise ValueError
        payload, signature = raw[:-32], raw[-32:]
        if not hmac.compare_digest(signature, hmac.digest(key, payload, "sha256")):
            raise ValueError
        values = json.loads(payload)
        if not isinstance(values, list) or len(values) != 6:
            raise ValueError
        version, actual, tier, rank, item_id, seen = values
        if version != 1 or actual != fingerprint:
            raise ValueError
        if any(type(number) is not int for number in (tier, rank, item_id, seen)):
            raise ValueError
        if not (1 <= tier <= 3 and 0 <= rank < 2**63 and 1 <= item_id < 2**63):
            raise ValueError
        if not 1 <= seen < MAX_SEARCH_RESULTS:
            raise ValueError
        return SearchPosition(tier=tier, rank=rank, item_id=item_id, seen=seen)
    except (ValueError, TypeError, UnicodeError, binascii.Error, json.JSONDecodeError):
        raise HTTPException(status_code=422, detail="invalid_cursor") from None
