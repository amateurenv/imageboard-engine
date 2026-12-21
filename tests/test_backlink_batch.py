"""интеграционные проверки публичного пакетного чтения обратных ссылок"""

import os
from pathlib import Path
from secrets import token_hex
from urllib.parse import urlsplit

import asyncpg
import httpx
import pytest
from redis.asyncio import Redis

from app.core.maintenance import Maintenance
from app.core.site_settings_repository import load_site_settings
from app.main import app

PATH = "/api/v1/posts/backlinks/check"


@pytest.mark.anyio
@pytest.mark.integration
async def test_backlink_batch(tmp_path: Path, anyio_backend: str) -> None:
    if anyio_backend != "asyncio":
        pytest.skip("asyncpg uses asyncio")
    dsn, redis_url = os.getenv("TEST_DATABASE_URL"), os.getenv("TEST_REDIS_URL")
    if not dsn or not redis_url:
        pytest.skip("isolated PostgreSQL and Redis required")
    db, cache = urlsplit(dsn), urlsplit(redis_url)
    assert (db.hostname, db.port, db.path) == ("localhost", 55495, "/stage9_test")
    assert (cache.hostname, cache.port) == ("127.0.0.1", 16401)
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=4)
    redis = Redis.from_url(redis_url, decode_responses=True)
    app.state.postgres_pool = pool
    app.state.redis_client = redis
    app.state.maintenance = Maintenance(tmp_path)
    app.state.site_settings = await load_site_settings(pool)
    board = await pool.fetchval(
        "INSERT INTO boards(slug,title) VALUES($1,'test') RETURNING id", f"b{token_hex(5)}"
    )
    boards = [board]
    try:
        thread = await pool.fetchval(
            "INSERT INTO threads(board_id,thread_number) VALUES($1,1) RETURNING id", board
        )
        anchor = await pool.fetchval(
            "INSERT INTO posts(thread_id,body) VALUES($1,'anchor') RETURNING id", thread
        )
        sources = await pool.fetch(
            "INSERT INTO posts(thread_id,body) SELECT $1,'private fixture text' "
            "FROM generate_series(1,22) RETURNING id", thread
        )
        ids = sorted(row["id"] for row in sources)
        await pool.executemany("INSERT INTO post_references VALUES($1,$2)", [
            (source, anchor) for source in ids
        ])
        transport = httpx.ASGITransport(app=app, client=(f"test-{token_hex(8)}", 100))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            async def check(after: int = 0) -> dict:
                response = await client.post(PATH, json={
                    "targets": [{"post_id": anchor, "after_id": after}]
                })
                assert response.status_code == 200, response.text
                assert response.headers["cache-control"] == "no-store"
                assert response.request.url.query == b""
                return response.json()["targets"][0]

            first = await check()
            assert first == await check()
            assert first == {
                "post_id": anchor, "available": True, "items": ids[:20],
                "next_after_id": ids[19], "has_more": True,
            }
            batch = await client.post(PATH, json={
                "targets": [{"post_id": anchor, "after_id": ids[19]}, {"post_id": ids[0]}]
            })
            assert batch.status_code == 200
            assert [page["items"] for page in batch.json()["targets"]] == [ids[20:], []]
            async with pool.acquire() as writer, writer.transaction():
                new = await writer.fetchval(
                    "INSERT INTO posts(thread_id,body) VALUES($1,'new') RETURNING id", thread
                )
                await writer.execute("INSERT INTO post_references VALUES($1,$2)", new, anchor)
                assert (await check(ids[19]))["items"] == ids[20:]
            second = await check(first["next_after_id"])
            assert second["items"] == [*ids[20:], new]
            assert not second["has_more"]
            assert (await check(second["next_after_id"]))["items"] == []

            insert_post = "INSERT INTO posts(thread_id,body) VALUES($1,'race') RETURNING id"
            other_board = await pool.fetchval(
                "INSERT INTO boards(slug,title) VALUES($1,'race') RETURNING id", f"b{token_hex(5)}"
            )
            boards.append(other_board)
            other_thread = await pool.fetchval(
                "INSERT INTO threads(board_id,thread_number) VALUES($1,1) RETURNING id", other_board
            )
            async with pool.acquire() as writer, writer.transaction():
                early = await writer.fetchval(insert_post, thread)
                await writer.execute("INSERT INTO post_references VALUES($1,$2)", early, anchor)
                async with pool.acquire() as other, other.transaction():
                    late = await other.fetchval(insert_post, other_thread, timeout=2)
                    await other.execute("INSERT INTO post_references VALUES($1,$2)", late, anchor)
                assert (await check(new))["items"] == [late]
            assert (await check(late))["items"] == []
            assert (await check(new))["items"] == [early, late]
            await pool.execute("DELETE FROM posts WHERE id=ANY($1::bigint[])", [early, late])

            await pool.execute("UPDATE posts SET is_hidden=true WHERE id=$1", ids[20])
            assert (await check(ids[19]))["items"] == [ids[21], new]
            await pool.execute("UPDATE posts SET is_hidden=false WHERE id=$1", ids[20])
            await pool.execute("DELETE FROM posts WHERE id=$1", ids[21])
            assert (await check(ids[19]))["items"] == [ids[20], new]
            await pool.execute("UPDATE boards SET is_active=false WHERE id=$1", board)
            assert not (await check())["available"]
            await pool.execute("UPDATE boards SET is_active=true WHERE id=$1", board)
            await pool.execute("UPDATE posts SET is_hidden=true WHERE id=$1", anchor)
            hidden = await check()
            await pool.execute("DELETE FROM posts WHERE id=$1", anchor)
            assert hidden == await check() == {
                "post_id": anchor, "available": False, "items": [],
                "next_after_id": 0, "has_more": False,
            }

            for targets in (
                [{"post_id": anchor}] * 2,
                [{"post_id": anchor + n} for n in range(11)],
                [{"post_id": "unlogged-marker"}],
            ):
                invalid = await client.post(PATH, json={"targets": targets})
                assert invalid.status_code == 422
                assert "unlogged-marker" not in invalid.text
            oversized = await client.post(
                PATH, content=b" " * 4097, headers={"Content-Type": "application/json"}
            )
            assert oversized.status_code == 413
            async with pool.acquire() as blocker, blocker.transaction():
                await blocker.execute("LOCK TABLE post_references IN ACCESS EXCLUSIVE MODE")
                timed = await client.post(PATH, json={"targets": [{"post_id": anchor}]})
                assert timed.status_code == 503
                assert timed.headers["cache-control"] == "no-store"
            for _ in range(30):
                limited = await client.post(PATH, json={"targets": [{"post_id": anchor}]})
                if limited.status_code == 429:
                    break
            assert limited.status_code == 429 and int(limited.headers["Retry-After"]) > 0
    finally:
        await pool.execute("DELETE FROM threads WHERE board_id=ANY($1::bigint[])", boards)
        await pool.execute("DELETE FROM boards WHERE id=ANY($1::bigint[])", boards)
        await pool.close()
        await redis.aclose()
