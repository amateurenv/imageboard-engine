"""правила избранного и личных уведомлений"""

import asyncio
import secrets
from typing import Any

from asyncpg import Pool, Record
from fastapi import HTTPException
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.search_cursor import (
    SearchPosition,
    decode_search_cursor,
    encode_search_cursor,
    search_fingerprint,
)
from app.core.urls import board_canonical_url, thread_canonical_url
from app.repositories.account_features import AccountFeaturesRepository
from app.schemas.account_features import FavoritesImport

MAX_SUBSCRIBERS = 1000


class AccountFeaturesService:
    def __init__(self, pool: Pool, redis: Redis) -> None:
        self.pool = pool
        self.redis = redis

    async def put_board(self, user_id: int, kind: str, slug: str) -> None:
        async with self.pool.acquire() as connection, connection.transaction():
            repo = AccountFeaturesRepository(connection)
            await repo.lock_user(user_id)
            board_id = await repo.resolve_board(kind, slug)
            if board_id is None:
                raise HTTPException(404, detail="board not found")
            if not await repo.put(user_id, "boards", board_id):
                raise HTTPException(409, detail={"code": "favorites_limit"})

    async def delete_board(self, user_id: int, kind: str, slug: str) -> None:
        async with self.pool.acquire() as connection, connection.transaction():
            repo = AccountFeaturesRepository(connection)
            await repo.lock_user(user_id)
            board_id = await repo.find_board(kind, slug)
            if board_id is not None:
                await repo.delete(user_id, "boards", board_id)

    async def put_thread(self, user_id: int, thread_id: int, kind: str) -> None:
        async with self.pool.acquire() as connection, connection.transaction():
            repo = AccountFeaturesRepository(connection)
            # порядок блокировок совпадает с транзакцией публикации ответа
            found = await repo.resolve_thread(thread_id, lock=True)
            if found is None:
                raise HTTPException(404, detail="thread not found")
            await repo.lock_user(user_id)
            if kind == "subscriptions":
                exists, total = await repo.subscription_capacity(user_id, thread_id)
                if not exists and total >= MAX_SUBSCRIBERS:
                    raise HTTPException(409, detail={"code": "thread_subscriber_limit"})
            if not await repo.put(user_id, kind, thread_id):
                raise HTTPException(409, detail={"code": "favorites_limit"})

    async def delete_thread(self, user_id: int, thread_id: int, kind: str) -> None:
        async with self.pool.acquire() as connection, connection.transaction():
            repo = AccountFeaturesRepository(connection)
            await repo.lock_user(user_id)
            await repo.delete(user_id, kind, thread_id)

    async def import_favorites(self, user_id: int, batch: FavoritesImport) -> None:
        async with self.pool.acquire() as connection, connection.transaction():
            repo = AccountFeaturesRepository(connection)
            # треды блокируются раньше пользователя и в общем порядке публикации
            for thread_id in sorted(set(batch.threads)):
                if await repo.resolve_thread(thread_id, lock=True) is None:
                    raise HTTPException(404, detail="thread not found")
            await repo.lock_user(user_id)
            for board in batch.boards:
                item = await repo.resolve_board(board.board_type, board.slug)
                if item is None:
                    raise HTTPException(404, detail="board not found")
                if not await repo.put(user_id, "boards", item):
                    raise HTTPException(409, detail={"code": "favorites_limit"})
            for thread_id in batch.threads:
                if not await repo.put(user_id, "threads", thread_id):
                    raise HTTPException(409, detail={"code": "favorites_limit"})

    async def page(self, user_id: int, kind: str, cursor: str | None, limit: int) -> dict[str, Any]:
        try:
            key_name = "search:cursor:key:v1"
            async with asyncio.timeout(1):
                await self.redis.set(key_name, secrets.token_hex(32), nx=True)
                key = await self.redis.get(key_name)
            if not isinstance(key, str):
                raise HTTPException(503, detail="cursor unavailable")
        except (RedisError, TimeoutError):
            raise HTTPException(503, detail="cursor unavailable") from None
        fingerprint = search_fingerprint(str(user_id), "account", "", "", kind)
        position = decode_search_cursor(cursor, fingerprint, key.encode()) if cursor else None
        before = position.item_id if position else None
        seen = position.seen if position else 0
        async with self.pool.acquire() as connection:
            repo = AccountFeaturesRepository(connection)
            rows = (
                await repo.list_notifications(user_id, before, limit + 1)
                if kind == "notifications"
                else await repo.list_resources(user_id, kind, before, limit + 1)
            )
        result = rows[:limit]
        next_cursor = None
        if len(rows) > limit and seen + limit < 1000:
            next_cursor = encode_search_cursor(
                SearchPosition(1, 0, result[-1]["id"], seen + limit), fingerprint, key.encode()
            )
        return {"items": [self.item(kind, row) for row in result], "next_cursor": next_cursor}

    async def count(self, user_id: int) -> int:
        async with self.pool.acquire() as connection:
            return await AccountFeaturesRepository(connection).unread_count(user_id)

    async def read(self, user_id: int, notification_id: int | None) -> None:
        async with self.pool.acquire() as connection, connection.transaction():
            repo = AccountFeaturesRepository(connection)
            if notification_id is not None:
                if not await repo.notification_visible(user_id, notification_id):
                    raise HTTPException(404, detail="notification not found")
            await repo.mark_read(user_id, notification_id)

    @staticmethod
    def item(kind: str, row: Record) -> dict[str, Any]:
        board_url = board_canonical_url(row["board_type"], row["slug"])
        if kind == "boards":
            return {
                "board_type": row["board_type"],
                "slug": row["slug"],
                "title": row["title"],
                "canonical_url": board_url,
                "is_nsfw": row["is_nsfw"],
            }
        thread_url = thread_canonical_url(row["board_type"], row["slug"], row["thread_number"])
        item = {
            "thread_id": row["id"],
            "board_type": row["board_type"],
            "slug": row["slug"],
            "thread_number": row["thread_number"],
            "canonical_url": thread_url,
            "is_archived": row["is_archived"],
        }
        if kind == "notifications":
            return {
                "id": row["id"],
                "post_id": row["post_id"],
                "canonical_url": f"{thread_url}#post-{row['post_id']}",
                "is_archived": row["is_archived"],
                "reasons": row["reasons"],
                "created_at": row["created_at"],
                "read_at": row["read_at"],
            }
        return item
