"""интеграционная проверка подачи жалоб"""

import asyncio
import os
import secrets
from pathlib import Path
from urllib.parse import urlsplit

import asyncpg
import httpx
import pytest
from fastapi import HTTPException
from redis.asyncio import Redis

from app.core.maintenance import Maintenance
from app.core.security import hash_token
from app.core.site_settings_repository import load_site_settings
from app.main import app
from app.repositories.reports import cleanup_reports
from app.services.spam import SpamService


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def report_services() -> tuple[str, str]:
    dsn, redis_url = os.getenv("TEST_DATABASE_URL"), os.getenv("TEST_REDIS_URL")
    if not dsn or not redis_url:
        pytest.skip("isolated TEST_DATABASE_URL and TEST_REDIS_URL required")
    database = urlsplit(dsn)
    redis = urlsplit(redis_url)
    if database.hostname not in {"localhost", "127.0.0.1", "::1"} or "test" not in database.path:
        pytest.fail("requires a dedicated local test database")
    if redis.hostname not in {"localhost", "127.0.0.1", "::1"}:
        pytest.fail("requires a dedicated local test Redis")
    return dsn, redis_url


@pytest.mark.anyio
async def test_reports(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, report_services: tuple[str, str]
) -> None:
    dsn, redis_url = report_services
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=10)
    assert pool is not None
    redis = Redis.from_url(redis_url, decode_responses=True)
    app.state.postgres_pool = pool
    app.state.redis_client = redis
    app.state.maintenance = Maintenance(tmp_path)
    app.state.site_settings = await load_site_settings(pool)
    suffix = secrets.token_hex(4)
    session = secrets.token_urlsafe(32)
    async with pool.acquire() as db:
        board = await db.fetchval(
            "INSERT INTO boards(slug,title) VALUES($1,'test') RETURNING id", f"r{suffix}"
        )
        thread = await db.fetchval(
            "INSERT INTO threads(board_id,thread_number) VALUES($1,1) RETURNING id", board
        )
        op = await db.fetchval(
            "INSERT INTO posts(thread_id,body) VALUES($1,'private') RETURNING id", thread
        )
        reply = await db.fetchval(
            "INSERT INTO posts(thread_id,body) VALUES($1,'reply') RETURNING id", thread
        )
        user = await db.fetchval(
            "INSERT INTO users(login,password_hash) VALUES($1,'x') RETURNING id", f"u{suffix}"
        )
        await db.execute(
            "INSERT INTO user_sessions(token_hash,user_id,expires_at) "
            "VALUES($1,$2,now()+interval '1 day')",
            hash_token(session),
            user,
        )
    transport = httpx.ASGITransport(
        app=app, client=(f"198.18.{secrets.randbelow(256)}.{secrets.randbelow(254) + 1}", 1234)
    )
    token = secrets.token_urlsafe(32)
    headers = {"X-Report-Guest-Token": token}
    body = {"target_type": "post", "target_id": op, "reason": "spam", "comment": "first"}
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        results = await asyncio.gather(
            *(client.post("/api/v1/reports", json=body, headers=headers) for _ in range(5))
        )
        assert [response.status_code for response in results] == [204] * 5
        limited = await client.post("/api/v1/reports", json=body, headers=headers)
        assert limited.status_code == 429 and int(limited.headers["retry-after"]) > 0
        async with pool.acquire() as db:
            row = await db.fetchrow("SELECT * FROM reports WHERE board_id=$1", board)
            assert row["target_type"] == "thread" and row["target_id"] == thread
            assert row["guest_token_hash"] == hash_token(token) and row["comment"] == "first"
        client.cookies.set("session_token", session)
        assert (await client.post("/api/v1/reports", json=body)).status_code == 403
        client.cookies.set("session_token", "invalid")
        assert (await client.post("/api/v1/reports", json=body, headers=headers)).status_code == 401
        client.cookies.set("session_token", session)
        client.cookies.set("csrf_token", "csrf")
        async with pool.acquire() as db:
            await db.execute("UPDATE posts SET is_hidden=true WHERE id=$1", reply)
        hidden = await client.post(
            "/api/v1/reports", json={**body, "target_id": reply}, headers={"X-CSRF-Token": "csrf"}
        )
        assert hidden.status_code == 404
        async with pool.acquire() as db:
            await db.execute("UPDATE posts SET is_hidden=false WHERE id=$1", reply)
        result = await client.post(
            "/api/v1/reports", json={**body, "target_id": reply}, headers={"X-CSRF-Token": "csrf"}
        )
        assert result.status_code == 204 and result.content == b""
        async with pool.acquire() as db:
            await db.execute("UPDATE threads SET is_archived=true WHERE id=$1", thread)
        assert (
            await client.post("/api/v1/reports", json=body, headers={"X-CSRF-Token": "csrf"})
        ).status_code == 204
        async with pool.acquire() as db:
            await db.execute("UPDATE threads SET is_hidden=true WHERE id=$1", thread)
        assert (
            await client.post("/api/v1/reports", json=body, headers={"X-CSRF-Token": "csrf"})
        ).status_code == 404
        async with pool.acquire() as db:
            await db.execute("DELETE FROM threads WHERE id=$1", thread)
            assert await db.fetchval("SELECT count(*) FROM reports WHERE board_id=$1", board) == 3
            await db.execute(
                "UPDATE reports SET created_at=now()-interval '181 days' WHERE board_id=$1", board
            )
            async with db.transaction():
                assert await cleanup_reports(db, 100) == (3, 0)
            await db.execute(
                "UPDATE reports SET resolved_at=now()-interval '91 days' WHERE board_id=$1", board
            )
            async with db.transaction():
                assert await cleanup_reports(db, 100) == (0, 3)
            second = await db.fetchval(
                "INSERT INTO threads(board_id,thread_number) VALUES($1,2) RETURNING id", board
            )
        result = await client.post(
            "/api/v1/reports",
            json={"target_type": "thread", "target_id": second, "reason": "other"},
            headers={"X-CSRF-Token": "csrf"},
        )
        assert result.status_code == 204
        async with pool.acquire() as db:
            await db.execute("DELETE FROM threads WHERE id=$1", second)
            await db.execute("DELETE FROM boards WHERE id=$1", board)
            assert await db.fetchval("SELECT count(*) FROM reports WHERE board_id=$1", board) == 1
            await db.execute("DELETE FROM reports WHERE board_id=$1", board)
        assert (
            await client.post("/api/v1/reports", json=body, headers={"X-CSRF-Token": "csrf"})
        ).status_code == 404
        app.state.redis_client = Redis.from_url("redis://127.0.0.1:1/0")
        result = await client.post("/api/v1/reports", json=body, headers={"X-CSRF-Token": "csrf"})
        assert result.status_code == 503
        await app.state.redis_client.aclose()
        assert token not in caplog.text and "first" not in caplog.text
    await redis.aclose()
    await pool.close()


@pytest.mark.anyio
async def test_report_rate_limits(report_services: tuple[str, str]) -> None:
    _, redis_url = report_services
    redis = Redis.from_url(redis_url, decode_responses=True)
    # настройки не используются этим ограничителем
    spam = SpamService(redis, None)  # type: ignore[arg-type]
    suffix = secrets.token_hex(8)
    for _ in range(10):
        await spam.check_report_limit(f"account-{suffix}", f"user:{suffix}", True)
    with pytest.raises(HTTPException) as error:
        await spam.check_report_limit(f"account-{suffix}", f"user:{suffix}", True)
    assert error.value.status_code == 429 and error.value.headers is not None
    for number in range(30):
        await spam.check_report_limit(f"ip-{suffix}", f"guest:{suffix}-{number}", False)
    with pytest.raises(HTTPException) as error:
        await spam.check_report_limit(f"ip-{suffix}", f"guest:{suffix}-31", False)
    assert error.value.status_code == 429 and error.value.headers is not None
    await redis.aclose()


@pytest.mark.anyio
async def test_reports_survive_admin_deletion(
    tmp_path: Path, report_services: tuple[str, str]
) -> None:
    dsn, redis_url = report_services
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=5)
    assert pool is not None
    redis = Redis.from_url(redis_url, decode_responses=True)
    app.state.postgres_pool = pool
    app.state.redis_client = redis
    app.state.maintenance = Maintenance(tmp_path)
    app.state.site_settings = await load_site_settings(pool)
    suffix, session = secrets.token_hex(4), secrets.token_urlsafe(32)
    async with pool.acquire() as db:
        board = await db.fetchval(
            "INSERT INTO boards(slug,title) VALUES($1,'test') RETURNING id", f"r{suffix}"
        )
        thread = await db.fetchval(
            "INSERT INTO threads(board_id,thread_number) VALUES($1,1) RETURNING id", board
        )
        await db.execute("INSERT INTO posts(thread_id,body) VALUES($1,'op')", thread)
        post = await db.fetchval(
            "INSERT INTO posts(thread_id,body) VALUES($1,'reply') RETURNING id", thread
        )
        user = await db.fetchval(
            "INSERT INTO users(login,password_hash,role) VALUES($1,'x','admin') RETURNING id",
            f"a{suffix}",
        )
        await db.execute(
            "INSERT INTO user_sessions(token_hash,user_id,expires_at) "
            "VALUES($1,$2,now()+interval '1 day')",
            hash_token(session),
            user,
        )
    transport = httpx.ASGITransport(app=app, client=("198.19.1.1", 1234))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        client.cookies.set("session_token", session)
        client.cookies.set("csrf_token", "csrf")
        headers = {"X-CSRF-Token": "csrf"}
        for kind, target in (("post", post), ("thread", thread)):
            result = await client.post(
                "/api/v1/reports",
                headers=headers,
                json={"target_type": kind, "target_id": target, "reason": "spam"},
            )
            assert result.status_code == 204
        assert (
            await client.delete(f"/api/v1/admin/posts/{post}", headers=headers)
        ).status_code == 204
        async with pool.acquire() as db:
            assert (
                await db.fetchval(
                    "SELECT count(*) FROM reports WHERE target_type='post' AND target_id=$1", post
                )
                == 1
            )
        assert (
            await client.delete(f"/api/v1/admin/boards/r{suffix}", headers=headers)
        ).status_code == 204
        async with pool.acquire() as db:
            assert await db.fetchval("SELECT count(*) FROM reports WHERE board_id=$1", board) == 2
            assert not await db.fetchval("SELECT EXISTS(SELECT 1 FROM threads WHERE id=$1)", thread)
            await db.execute("DELETE FROM reports WHERE board_id=$1", board)
            await db.execute("DELETE FROM users WHERE id=$1", user)
    await redis.aclose()
    await pool.close()
