"""публичный поиск с ограничением нагрузки"""

import asyncio
import hashlib
import re
import secrets
import unicodedata
from typing import Any

from asyncpg import Pool, QueryCanceledError, Record
from fastapi import HTTPException
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.search_cursor import (
    MAX_SEARCH_RESULTS,
    SearchPosition,
    decode_search_cursor,
    encode_search_cursor,
    search_fingerprint,
)
from app.core.urls import board_canonical_url, thread_canonical_url
from app.repositories.search import SearchRepository

# атомарный token bucket и ограничитель одновременных запросов между процессами
ACQUIRE = """
local now = redis.call('TIME')
local ms = tonumber(now[1])*1000 + math.floor(tonumber(now[2])/1000)
local data = redis.call('HMGET', KEYS[1], 'tokens', 'at')
local tokens = tonumber(data[1]) or 10
local at = tonumber(data[2]) or ms
tokens = math.min(10, tokens + math.max(0,ms-at)*0.0005)
redis.call('ZREMRANGEBYSCORE',KEYS[2],'-inf',ms)
if tokens < tonumber(ARGV[1]) then
  redis.call('HSET',KEYS[1],'tokens',tokens,'at',ms)
  redis.call('PEXPIRE',KEYS[1],120000)
  return -math.ceil((tonumber(ARGV[1])-tokens)*2)
end
if redis.call('ZCARD',KEYS[2]) >= 4 then return 1 end
redis.call('HSET',KEYS[1],'tokens',tokens-tonumber(ARGV[1]),'at',ms)
redis.call('PEXPIRE',KEYS[1],120000)
redis.call('ZADD',KEYS[2],ms+5000,ARGV[2])
redis.call('PEXPIRE',KEYS[2],10000)
return 0
"""


class SearchService:
    def __init__(self, pool: Pool, redis: Redis) -> None:
        self.pool = pool
        self.redis = redis

    async def search(
        self, *, query: str, scope: str, board_type: str | None, board: str | None,
        category: str, limit: int | None, cursor: str | None, ip: str,
    ) -> dict[str, Any]:
        query = unicodedata.normalize("NFC", query.strip())
        if not 2 <= len(query) <= 200 or len(re.findall(r"\w+", query)) > 10:
            raise HTTPException(422, detail="invalid_search_query")
        if scope == "global" and (board is not None or board_type is not None):
            raise HTTPException(422, detail="invalid_search_scope")
        if scope == "board" and (not board or not board_type or category in {"boards", "users"}):
            raise HTTPException(422, detail="invalid_search_scope")
        if category == "all" and (cursor is not None or limit is not None):
            raise HTTPException(422, detail="invalid_search_pagination")
        categories = (["boards", "users", "threads", "comments"] if scope == "global"
                      else ["threads", "comments"]) if category == "all" else [category]
        token = secrets.token_hex(16)
        ip_hash = hashlib.sha256(ip.encode()).hexdigest()
        semaphore = "search:active:v1"
        try:
            async with asyncio.timeout(0.5):
                decision = await self.redis.eval(
                    ACQUIRE, 2, f"search:rate:{ip_hash}", semaphore, len(categories), token
                )
            if decision < 0:
                raise HTTPException(
                    429, detail="search_rate_limit", headers={"Retry-After": str(-decision)}
                )
            if decision != 0:
                raise HTTPException(503, detail="search_busy", headers={"Retry-After": "1"})
        except (RedisError, TimeoutError):
            raise HTTPException(503, detail="search_unavailable") from None
        try:
            async with asyncio.timeout(2):
                return await self._execute(query, scope, board_type, board, categories,
                                           category, limit, cursor)
        except (TimeoutError, QueryCanceledError):
            raise HTTPException(503, detail="search_timeout") from None
        except RedisError:
            raise HTTPException(503, detail="search_unavailable") from None
        finally:
            try:
                async with asyncio.timeout(0.25):
                    await self.redis.zrem(semaphore, token)
            except (RedisError, TimeoutError):
                pass

    async def _execute(
        self, query: str, scope: str, board_type: str | None, board: str | None,
        categories: list[str], category: str, limit: int | None, cursor: str | None,
    ) -> dict[str, Any]:
        key_name = "search:cursor:key:v1"
        await self.redis.set(key_name, secrets.token_hex(32), nx=True)
        key = await self.redis.get(key_name)
        if not isinstance(key, str):
            raise HTTPException(503, detail="search_unavailable")
        async with self.pool.acquire(timeout=0.5) as conn, conn.transaction():
            await conn.execute("SET LOCAL statement_timeout = '500ms'")
            # общий план не учитывает частоту лексемы и область конкретного запроса
            await conn.execute("SET LOCAL plan_cache_mode = force_custom_plan")
            repository = SearchRepository(conn)
            normalized, nodes = await repository.normalize(query)
            if not nodes:
                raise HTTPException(422, detail="search_query_empty")
            board_id = None
            if scope == "board":
                assert board is not None and board_type is not None
                board_id = await repository.board_id(board, board_type)
                if board_id is None:
                    raise HTTPException(404, detail="board not found")
            groups = []
            for kind in categories:
                fingerprint = search_fingerprint(
                    normalized, scope, board_type or "", board or "", kind
                )
                position = (
                    decode_search_cursor(cursor, fingerprint, key.encode()) if cursor else None
                )
                page_size = 5 if category == "all" else (limit or 20)
                seen = position.seen if position else 0
                page_size = min(page_size, MAX_SEARCH_RESULTS - seen)
                rows = await repository.page(
                    normalized, kind, board_id, position.tier if position else None,
                    position.rank if position else None, position.item_id if position else None,
                    page_size + 1,
                )
                next_cursor = None
                if len(rows) > page_size and seen + page_size < MAX_SEARCH_RESULTS:
                    last = rows[page_size - 1]
                    next_cursor = encode_search_cursor(
                        SearchPosition(last["tier"], last["rank"], last["id"], seen + page_size),
                        fingerprint, key.encode(),
                    )
                groups.append({"type": kind, "items": [self._item(kind, row)
                               for row in rows[:page_size]], "next_cursor": next_cursor})
            return {"type": "all", "groups": groups} if category == "all" else groups[0]

    @staticmethod
    def _item(kind: str, row: Record) -> dict[str, Any]:
        slug, board_type = row["slug"], row["board_type"]
        board_url = board_canonical_url(board_type, slug)
        if kind == "boards":
            return {"slug": slug, "title": row["title"], "is_nsfw": row["is_nsfw"],
                    "canonical_url": board_url}
        if kind == "users":
            return {"handle": slug, "display_name": row["title"], "canonical_url": board_url}
        url = thread_canonical_url(board_type, slug, row["thread_number"])
        item = {"board": {"type": board_type, "slug": slug, "canonical_url": board_url},
                "thread_number": row["thread_number"], "canonical_url": url,
                "excerpt": row["excerpt"], "is_archived": row["is_archived"],
                "created_at": row["created_at"]}
        if kind == "threads":
            item["subject"] = row["subject"]
        else:
            item["id"] = row["id"]
            item["canonical_url"] += f"#post-{row['id']}"
        return item
