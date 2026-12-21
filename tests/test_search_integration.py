"""изолированные интеграционные проверки поиска"""

import json
import os
import secrets
from urllib.parse import urlsplit

import asyncpg
import httpx
import pytest
from redis.asyncio import Redis

from app.main import app
from app.repositories.search import SearchRepository


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
@pytest.mark.integration
async def test_search_visibility_scope_cursor_and_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    dsn = os.getenv("TEST_DATABASE_URL")
    redis_url = os.getenv("TEST_REDIS_URL")
    if not dsn or not redis_url:
        pytest.skip("isolated TEST_DATABASE_URL and TEST_REDIS_URL required")
    if urlsplit(dsn).path != "/search_test" or urlsplit(redis_url).port != 16399:
        pytest.fail("search integration target must be isolated search_test and port 16399")
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=4)
    redis = Redis.from_url(redis_url, decode_responses=True)
    assert pool is not None
    board = None
    owner = None
    handle = f"search{secrets.token_hex(6)}"
    client_prefix = f"198.18.{secrets.randbelow(256)}"
    try:
        async with pool.acquire() as db:
            board = await db.fetchval(
                "INSERT INTO boards(slug,title) VALUES('searchtest','Ёжики') RETURNING id"
            )
            owner = await db.fetchval(
                "INSERT INTO users(login,password_hash) VALUES($1,'x') RETURNING id", handle
            )
            await db.execute(
                "INSERT INTO boards(slug,title,board_type,owner_user_id) "
                "VALUES($2,'Ёжики','profile',$1)",
                owner,
                handle,
            )
            thread = await db.fetchval(
                "INSERT INTO threads(board_id,thread_number,subject,is_archived) "
                "VALUES($1,1,'SECRET_HIDDEN_TITLE Ёжики',true) RETURNING id",
                board,
            )
            op = await db.fetchval(
                "INSERT INTO posts(thread_id,body) "
                "VALUES($1,'SECRET_HIDDEN_OP Ёжики бегают running') RETURNING id",
                thread,
            )
            comment = await db.fetchval(
                "INSERT INTO posts(thread_id,body,author_user_id) "
                "VALUES($1,'Ёжики бегают running',$2) RETURNING id",
                thread,
                owner,
            )
            for i in range(7):
                await db.execute(
                    "INSERT INTO posts(thread_id,body) VALUES($1,$2)",
                    thread,
                    f"Ёжики бегают running {i}",
                )
        app.state.postgres_pool = pool
        app.state.redis_client = redis
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=(f"{client_prefix}.1", 100)),
            base_url="http://test",
        ) as client:
            result = await client.get("/api/v1/search", params={"q": "ЕЖИКИ"})
            assert result.status_code == 200, result.text
            assert result.headers["cache-control"] == "no-store"
            groups = {g["type"]: g for g in result.json()["groups"]}
            assert all(groups[k]["items"] for k in ("boards", "users", "threads", "comments"))
            assert groups["threads"]["items"][0]["is_archived"] is True
            assert len(groups["comments"]["items"]) == 5
            assert groups["comments"]["next_cursor"]
            async with pool.acquire() as db:
                await db.execute("UPDATE posts SET is_hidden=true WHERE id=$1", comment)
            next_page = await client.get(
                "/api/v1/search",
                params={
                    "q": "ЕЖИКИ",
                    "type": "comments",
                    "cursor": groups["comments"]["next_cursor"],
                },
            )
            assert next_page.status_code == 200, next_page.text
            assert not (
                {p["id"] for p in groups["comments"]["items"]}
                & {p["id"] for p in next_page.json()["items"]}
            )
            assert comment not in [p["id"] for p in next_page.json()["items"]]
            async with pool.acquire() as db:
                await db.execute("UPDATE posts SET is_hidden=false WHERE id=$1", comment)
            for item in groups["comments"]["items"]:
                assert "subject" not in item and "author_user_id" not in item
            async with pool.acquire() as db:
                await db.execute("UPDATE posts SET is_hidden=true WHERE id=$1", op)
            hidden = await client.get(
                "/api/v1/search",
                params={
                    "q": "ежик",
                    "scope": "board",
                    "board_type": "public",
                    "board": "searchtest",
                },
            )
            assert hidden.status_code == 200, hidden.text
            hidden_groups = {g["type"]: g for g in hidden.json()["groups"]}
            assert not hidden_groups["threads"]["items"]
            assert hidden_groups["comments"]["items"]
            assert "SECRET_HIDDEN_TITLE" not in json.dumps(hidden.json())
            assert "SECRET_HIDDEN_OP" not in json.dumps(hidden.json())
            assert "Ёжики" not in str(
                [x.get("subject") for x in hidden_groups["comments"]["items"]]
            )
            async with pool.acquire() as db:
                await db.execute("UPDATE posts SET is_hidden=false WHERE id=$1", op)
            restored = await client.get("/api/v1/search", params={"q": "ежик", "type": "threads"})
            assert restored.status_code == 200 and len(restored.json()["items"]) == 1
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=(f"{client_prefix}.2", 100)),
            base_url="http://test",
        ) as client:
            mixed = await client.get(
                "/api/v1/search", params={"q": "ЕЖИКИ run", "type": "comments"}
            )
            assert mixed.status_code == 200 and len(mixed.json()["items"]) == 8
            anonymous_result = next(item for item in mixed.json()["items"] if item["id"] == comment)
            assert "author_user_id" not in anonymous_result
            assert handle not in json.dumps(anonymous_result)
            prefix = await client.get("/api/v1/search", params={"q": "searchte", "type": "boards"})
            assert prefix.status_code == 200 and prefix.json()["items"][0]["slug"] == "searchtest"
            bad = await client.get(
                "/api/v1/search", params={"q": "ежик", "type": "comments", "cursor": "bad"}
            )
            assert bad.status_code == 422 and bad.headers["cache-control"] == "no-store"
            async with pool.acquire() as db:
                await db.execute("UPDATE posts SET is_hidden=true WHERE id=$1", comment)
            hidden_comment = await client.get(
                "/api/v1/search", params={"q": "ежик", "type": "comments"}
            )
            assert comment not in [p["id"] for p in hidden_comment.json()["items"]]
            async with pool.acquire() as db:
                await db.execute("DELETE FROM posts WHERE id=$1", comment)
                await db.execute("UPDATE threads SET is_hidden=true WHERE id=$1", thread)
            hidden_thread = await client.get(
                "/api/v1/search", params={"q": "ежик", "type": "comments"}
            )
            assert hidden_thread.json()["items"] == []
            async with pool.acquire() as db:
                await db.execute("UPDATE threads SET is_hidden=false WHERE id=$1", thread)
                await db.execute("UPDATE boards SET is_active=false WHERE id=$1", board)
            inactive = await client.get("/api/v1/search", params={"q": "ежик", "type": "threads"})
            assert inactive.json()["items"] == []
            missing = await client.get(
                "/api/v1/search",
                params={
                    "q": "ежик",
                    "scope": "board",
                    "board_type": "public",
                    "board": "searchtest",
                },
            )
            assert missing.status_code == 404
            async with pool.acquire() as db:
                await db.execute("UPDATE boards SET is_active=true WHERE id=$1", board)
                await db.execute("DELETE FROM threads WHERE id=$1", thread)
            removed = await client.get(
                "/api/v1/search", params={"q": "ежик", "type": "threads"}
            )
            assert removed.status_code == 200 and removed.json()["items"] == []
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=(f"{client_prefix}.3", 100)),
            base_url="http://test",
        ) as client:
            for _ in range(10):
                allowed = await client.get("/api/v1/search", params={"q": "ежик", "type": "boards"})
                assert allowed.status_code == 200
            blocked = await client.get("/api/v1/search", params={"q": "ежик", "type": "boards"})
            assert blocked.status_code == 429 and int(blocked.headers["retry-after"]) >= 1

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=(f"{client_prefix}.5", 100)),
            base_url="http://test",
        ) as client:
            profile_scope = await client.get(
                "/api/v1/search",
                params={
                    "q": "ежик",
                    "scope": "board",
                    "board_type": "profile",
                    "board": handle,
                },
            )
            assert profile_scope.status_code == 200
            assert all(not group["items"] for group in profile_scope.json()["groups"])
            wrong_type = await client.get(
                "/api/v1/search",
                params={
                    "q": "ежик",
                    "scope": "board",
                    "board_type": "profile",
                    "board": handle,
                    "type": "users",
                },
            )
            assert wrong_type.status_code == 422
            stop_words = await client.get("/api/v1/search", params={"q": "и в на"})
            assert stop_words.status_code == 422
            too_many = await client.get("/api/v1/search", params={"q": " ".join(["ёжик"] * 11)})
            assert too_many.status_code == 422

        plans = []
        original_page = SearchRepository.page

        async def checked_page(self: SearchRepository, *args: object) -> list:
            plans.append(await self.connection.fetchval("SHOW plan_cache_mode"))
            return await original_page(self, *args)  # type: ignore[arg-type]

        with monkeypatch.context() as checks:
            checks.setattr(SearchRepository, "page", checked_page)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=(f"{client_prefix}.6", 100)),
                base_url="http://test",
            ) as client:
                for _ in range(7):
                    result = await client.get(
                        "/api/v1/search", params={"q": "ежик", "type": "comments"}
                    )
                    assert result.status_code == 200
            assert plans == ["force_custom_plan"] * 7

        async def slow_page(self: object, *args: object) -> list:
            await self.connection.fetch("SELECT pg_sleep(0.7)")  # type: ignore[attr-defined]
            return []

        monkeypatch.setattr("app.repositories.search.SearchRepository.page", slow_page)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=(f"{client_prefix}.4", 100)),
            base_url="http://test",
        ) as client:
            timed_out = await client.get("/api/v1/search", params={"q": "ежик", "type": "boards"})
            assert timed_out.status_code == 503 and timed_out.json()["detail"] == "search_timeout"
    finally:
        if board is not None:
            async with pool.acquire() as db:
                await db.execute("DELETE FROM threads WHERE board_id=$1", board)
                await db.execute("DELETE FROM boards WHERE id=$1", board)
                if owner is not None:
                    await db.execute("DELETE FROM users WHERE id=$1", owner)
        await redis.aclose()
        await pool.close()
