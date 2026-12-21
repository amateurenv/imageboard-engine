"""ограничения и приватность поиска"""

import asyncio
import os
import secrets
from typing import cast
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import pytest
from asyncpg import Pool
from fastapi import HTTPException
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from app.api.search_privacy import SearchPrivacyMiddleware
from app.services.search import ACQUIRE, SearchService


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("decision", "status"), [(-4, 429), (1, 503), (RedisConnectionError(), 503)]
)
async def test_search_rate_limiter_fails_closed(decision: object, status: int) -> None:
    redis = AsyncMock()
    if isinstance(decision, Exception):
        redis.eval.side_effect = decision
    else:
        redis.eval.return_value = decision
    service = SearchService(cast(Pool, object()), cast(Redis, redis))
    with pytest.raises(HTTPException) as exc:
        await service.search(
            query="ёжик",
            scope="global",
            board_type=None,
            board=None,
            category="comments",
            limit=None,
            cursor=None,
            ip="198.18.0.1",
        )
    assert exc.value.status_code == status
    if status == 429:
        assert exc.value.headers == {"Retry-After": "4"}


@pytest.mark.anyio
async def test_privacy_keeps_query_from_server_scope_and_disables_cache() -> None:
    scope = {"type": "http", "path": "/api/v1/search/", "query_string": b"q=secret"}
    received = []
    sent = []

    async def app(inner_scope: dict, receive: object, send: object) -> None:
        received.append(inner_scope["query_string"])
        await send({"type": "http.response.start", "status": 422, "headers": []})  # type: ignore[operator]

    async def sender(message: dict) -> None:
        sent.append(message)

    await SearchPrivacyMiddleware(app)(scope, AsyncMock(), sender)  # type: ignore[arg-type]
    assert received == [b"q=secret"]
    assert scope["query_string"] == b""
    assert (b"cache-control", b"no-store") in sent[0]["headers"]


@pytest.mark.anyio
@pytest.mark.integration
async def test_real_redis_limits_concurrency_and_bucket() -> None:
    url = os.getenv("TEST_REDIS_URL")
    if not url:
        pytest.skip("isolated TEST_REDIS_URL required")
    if urlsplit(url).port != 16399:
        pytest.fail("search integration target must be isolated port 16399")
    redis = Redis.from_url(url, decode_responses=True)
    suffix = secrets.token_hex(8)
    rate, active = f"test:search:rate:{suffix}", f"test:search:active:{suffix}"
    try:
        results = await asyncio.gather(
            *(redis.eval(ACQUIRE, 2, rate, active, 1, str(i)) for i in range(8))
        )
        assert results.count(0) == 4 and results.count(1) == 4
        await redis.delete(active)
        assert await redis.eval(ACQUIRE, 2, rate, active, 10, "excess") < 0
    finally:
        await redis.delete(rate, active)
        await redis.aclose()
