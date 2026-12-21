"""изолированные интеграционные проверки избранного и уведомлений"""

import asyncio
import os
import secrets
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
import httpx
import pytest
from redis.asyncio import Redis

from app.core.maintenance import Maintenance
from app.core.security import hash_token
from app.core.site_settings_repository import load_site_settings
from app.main import app
from app.repositories.account_features import AccountFeaturesRepository, create_notifications
from app.repositories.threads import Publication, ThreadsRepository
from app.schemas.account_features import FavoritesImport
from app.services.account_features import AccountFeaturesService


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
@pytest.mark.integration
async def test_favorites_notifications_and_visibility(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dsn, redis_url = os.getenv("TEST_DATABASE_URL"), os.getenv("TEST_REDIS_URL")
    if not dsn or not redis_url:
        pytest.skip("isolated TEST_DATABASE_URL and TEST_REDIS_URL required")
    db_target, redis_target = urlsplit(dsn), urlsplit(redis_url)
    if (
        db_target.hostname not in {"localhost", "127.0.0.1"}
        or db_target.path != "/stage9_test"
        or db_target.port != 55495
    ):
        pytest.fail("requires isolated stage9_test database")
    if redis_target.hostname not in {"localhost", "127.0.0.1"} or redis_target.port != 16401:
        pytest.fail("requires isolated Redis on port 16401")
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=10)
    redis = Redis.from_url(redis_url, decode_responses=True)
    assert pool is not None
    suffix = secrets.token_hex(4)
    async with pool.acquire() as db:
        a = await db.fetchval(
            "INSERT INTO users(login,password_hash) VALUES($1,'x') RETURNING id", f"a{suffix}"
        )
        b = await db.fetchval(
            "INSERT INTO users(login,password_hash) VALUES($1,'x') RETURNING id", f"b{suffix}"
        )
        board = await db.fetchval(
            "INSERT INTO boards(slug,title) VALUES($1,'test') RETURNING id", f"b{suffix}"
        )
        board2 = await db.fetchval(
            "INSERT INTO boards(slug,title) VALUES($1,'test') RETURNING id", f"c{suffix}"
        )
        thread = await db.fetchval(
            "INSERT INTO threads(board_id,thread_number,subject) "
            "VALUES($1,1,'thread') RETURNING id",
            board,
        )
        op = await db.fetchval(
            "INSERT INTO posts(thread_id,body,author_user_id) "
            "VALUES($1,'anonymous op',$2) RETURNING id",
            thread,
            a,
        )
        for user, token in ((a, f"a{suffix}"), (b, f"b{suffix}")):
            await db.execute(
                "INSERT INTO user_sessions(token_hash,user_id,expires_at) "
                "VALUES($1,$2,now()+interval '1 day')",
                hash_token(token),
                user,
            )
    app.state.postgres_pool = pool
    app.state.redis_client = redis
    app.state.maintenance = Maintenance(tmp_path)
    app.state.site_settings = await load_site_settings(pool)
    transport = httpx.ASGITransport(
        app=app, client=(f"198.18.{secrets.randbelow(256)}.{secrets.randbelow(254) + 1}", 100)
    )
    ca = httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
        cookies={"session_token": f"a{suffix}", "csrf_token": "c"},
        headers={"X-CSRF-Token": "c"},
    )
    cb = httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
        cookies={"session_token": f"b{suffix}", "csrf_token": "c"},
        headers={"X-CSRF-Token": "c"},
    )
    try:
        path = f"/api/v1/me/favorites/boards/public/b{suffix}"
        assert (await ca.put(path, headers={"X-CSRF-Token": ""})).status_code == 403
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as guest:
            denied = await guest.get("/api/v1/me/notifications")
            assert denied.status_code == 401 and denied.headers["cache-control"] == "no-store"
        failed_import = await ca.post(
            "/api/v1/me/favorites/import",
            json={
                "boards": [
                    {"board_type": "public", "slug": f"b{suffix}"},
                    {"board_type": "public", "slug": "missing"},
                ]
            },
        )
        assert failed_import.status_code == 404
        assert (await ca.get("/api/v1/me/favorites?type=boards")).json()["items"] == []
        assert (
            await ca.post("/api/v1/me/favorites/import", json={"threads": [thread] * 51})
        ).status_code == 422
        assert (
            await ca.post("/api/v1/me/favorites/import", json={"threads": [True]})
        ).status_code == 422
        assert (
            await ca.post(
                "/api/v1/me/favorites/import",
                json={
                    "boards": [{"board_type": "public", "slug": f"b{suffix}"}],
                    "threads": [thread],
                },
            )
        ).status_code == 204
        assert (await ca.put(path)).status_code == 204
        assert (await ca.put(path)).status_code == 204
        assert (await cb.get("/api/v1/me/favorites?type=boards")).json()["items"] == []
        assert len((await ca.get("/api/v1/me/favorites?type=boards")).json()["items"]) == 1
        assert (await ca.put(f"/api/v1/me/favorites/boards/public/c{suffix}")).status_code == 204
        first = (await ca.get("/api/v1/me/favorites?type=boards&limit=1")).json()
        assert first["next_cursor"]
        second = (
            await ca.get(
                "/api/v1/me/favorites",
                params={"type": "boards", "limit": 1, "cursor": first["next_cursor"]},
            )
        ).json()
        assert first["items"][0]["slug"] != second["items"][0]["slug"]
        assert (
            await cb.get(
                "/api/v1/me/favorites", params={"type": "boards", "cursor": first["next_cursor"]}
            )
        ).status_code == 422
        assert (await ca.put(f"/api/v1/me/favorites/threads/{thread}")).status_code == 204
        assert (await ca.get("/api/v1/me/thread-subscriptions")).json()["items"] == []
        assert (await ca.put(f"/api/v1/me/thread-subscriptions/{thread}")).status_code == 204
        assert (await ca.put(f"/api/v1/me/thread-subscriptions/{thread}")).status_code == 204
        assert (await cb.put(f"/api/v1/me/thread-subscriptions/{thread}")).status_code == 204
        repository = ThreadsRepository(pool)
        created = await repository.create_post(
            thread_id=thread,
            author_name=None,
            body=f">>{op} reply",
            reference_ids=[op],
            author_user_id=b,
        )
        assert created is not None
        data = (await ca.get("/api/v1/me/notifications")).json()["items"]
        assert len(data) == 1 and set(data[0]["reasons"]) == {
            "op_reply",
            "reference",
            "subscription",
        }
        assert "author_user_id" not in str(data) and f"a{suffix}" not in str(data)
        assert (await cb.get("/api/v1/me/notifications")).json()["items"] == []
        service = AccountFeaturesService(pool, redis)
        for importing in (False, True):
            await service.delete_thread(b, thread, "threads")
            async with pool.acquire() as db, db.transaction():
                assert await repository.lock_reply_thread(db, thread)
                operation = (
                    service.import_favorites(b, FavoritesImport(threads=[thread]))
                    if importing
                    else service.put_thread(b, thread, "threads")
                )
                pending = asyncio.create_task(operation)
                try:
                    await asyncio.sleep(0.05)
                    assert not pending.done()
                    await asyncio.wait_for(
                        repository.create_post_in_transaction(
                            db,
                            thread_id=thread,
                            author_name=None,
                            body="concurrent favorite",
                            reference_ids=[],
                            author_user_id=a,
                            deletion_password_hash=None,
                        ),
                        timeout=2,
                    )
                except BaseException:
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)
                    raise
            await asyncio.wait_for(pending, timeout=2)
        async with pool.acquire() as db, db.transaction():
            await create_notifications(db, created.post.id, thread, b)
        assert (await ca.get("/api/v1/me/notifications/unread-count")).json()["count"] == 1
        request_payload = {
            "body": f">>{op} HTTP reply",
            "author_mode": "anonymous",
            "expected_actor_id": b,
            "publication_key": str(uuid4()),
        }
        posted = await cb.post(f"/api/v1/threads/{thread}/posts", json=request_payload)
        assert posted.status_code == 200, posted.text
        repeated = await cb.post(f"/api/v1/threads/{thread}/posts", json=request_payload)
        assert repeated.status_code == 409
        async with pool.acquire() as db:
            assert (
                await db.fetchval(
                    "SELECT count(*) FROM notifications WHERE post_id=$1", posted.json()["id"]
                )
                == 1
            )
        publication = Publication(key_hash=hash_token(f"publication-{suffix}"))
        sent = await repository.create_post(
            thread_id=thread,
            author_name=None,
            body="idempotency",
            reference_ids=[],
            author_user_id=b,
            publication=publication,
        )
        assert sent is not None
        notifications_first = (await ca.get("/api/v1/me/notifications?limit=1")).json()
        assert notifications_first["next_cursor"]
        notifications_next = (
            await ca.get(
                "/api/v1/me/notifications",
                params={"limit": 1, "cursor": notifications_first["next_cursor"]},
            )
        ).json()
        assert notifications_first["items"][0]["id"] != notifications_next["items"][0]["id"]
        assert (
            await cb.get(
                "/api/v1/me/notifications", params={"cursor": notifications_first["next_cursor"]}
            )
        ).status_code == 422
        with pytest.raises(asyncpg.UniqueViolationError):
            await repository.create_post(
                thread_id=thread,
                author_name=None,
                body="idempotency",
                reference_ids=[],
                author_user_id=b,
                publication=publication,
            )
        async with pool.acquire() as db:
            assert (
                await db.fetchval(
                    "SELECT count(*) FROM notifications WHERE post_id=$1", sent.post.id
                )
                == 1
            )
            before_posts = await db.fetchval(
                "SELECT count(*) FROM posts WHERE thread_id=$1", thread
            )

        async def fail_notifications(*args: object) -> None:
            raise RuntimeError("forced rollback")

        with monkeypatch.context() as context:
            context.setattr("app.repositories.threads.create_notifications", fail_notifications)
            with pytest.raises(RuntimeError, match="forced rollback"):
                await repository.create_post(
                    thread_id=thread,
                    author_name=None,
                    body="rollback",
                    reference_ids=[],
                    author_user_id=b,
                )
        async with pool.acquire() as db:
            assert (
                await db.fetchval("SELECT count(*) FROM posts WHERE thread_id=$1", thread)
                == before_posts
            )
        notification = data[0]["id"]
        assert (await cb.post(f"/api/v1/me/notifications/{notification}/read")).status_code == 404
        assert (await ca.post(f"/api/v1/me/notifications/{2**63 - 1}/read")).status_code == 404
        assert (await ca.post(f"/api/v1/me/notifications/{notification}/read")).status_code == 204
        assert (await ca.post(f"/api/v1/me/notifications/{notification}/read")).status_code == 204
        assert (await ca.get("/api/v1/me/notifications/unread-count")).json()["count"] == 2
        async with pool.acquire() as db:
            await db.execute("UPDATE posts SET is_hidden=true WHERE id=$1", op)
        hidden_op = (await ca.get("/api/v1/me/notifications")).json()["items"]
        assert hidden_op and all(item["reasons"] == ["subscription"] for item in hidden_op)
        assert "anonymous op" not in str(hidden_op)
        async with pool.acquire() as db:
            await db.execute("UPDATE posts SET is_hidden=false WHERE id=$1", op)
        assert (await ca.post("/api/v1/me/notifications/read-all")).status_code == 204
        assert (await ca.get("/api/v1/me/notifications/unread-count")).json()["count"] == 0
        older = await repository.create_post(
            thread_id=thread, author_name=None, body="older", reference_ids=[], author_user_id=b
        )
        assert older is not None
        async with pool.acquire() as blocker, pool.acquire() as reader:
            old_id = await blocker.fetchval(
                "SELECT id FROM notifications WHERE user_id=$1 AND post_id=$2", a, older.post.id
            )
            block_tx = blocker.transaction()
            await block_tx.start()
            await blocker.fetchrow("SELECT id FROM notifications WHERE id=$1 FOR UPDATE", old_id)
            reader_tx = reader.transaction()
            await reader_tx.start()
            task = asyncio.create_task(AccountFeaturesRepository(reader).mark_read(a, None))
            try:
                for _ in range(100):
                    state = await blocker.fetchval(
                        "SELECT wait_event_type FROM pg_stat_activity WHERE pid=$1",
                        reader.get_server_pid(),
                    )
                    if state == "Lock":
                        break
                    await asyncio.sleep(0.01)
                assert state == "Lock"
                newer = await repository.create_post(
                    thread_id=thread,
                    author_name=None,
                    body="newer",
                    reference_ids=[],
                    author_user_id=b,
                )
                assert newer is not None
            finally:
                await block_tx.commit()
            await task
            await reader_tx.commit()
        assert (await ca.get("/api/v1/me/notifications/unread-count")).json()["count"] == 1
        async with pool.acquire() as db:
            await db.execute("UPDATE threads SET is_hidden=true WHERE id=$1", thread)
        assert (await ca.get("/api/v1/me/favorites?type=threads")).json()["items"] == []
        assert (await ca.get("/api/v1/me/notifications")).json()["items"] == []
        async with pool.acquire() as db:
            await db.execute(
                "UPDATE threads SET is_hidden=false,is_archived=true WHERE id=$1", thread
            )
        assert (await ca.get("/api/v1/me/favorites?type=threads")).json()["items"][0][
            "is_archived"
        ] is True
        assert notification in [
            item["id"] for item in (await ca.get("/api/v1/me/notifications")).json()["items"]
        ]
        async with pool.acquire() as db:
            await db.execute("UPDATE boards SET is_active=false WHERE id=$1", board)
        visible_boards = (await ca.get("/api/v1/me/favorites?type=boards")).json()["items"]
        assert all(item["slug"] != f"b{suffix}" for item in visible_boards)
        assert (await ca.get("/api/v1/me/notifications/unread-count")).json()["count"] == 0
        async with pool.acquire() as db:
            await db.execute("UPDATE boards SET is_active=true WHERE id=$1", board)
        visible_boards = (await ca.get("/api/v1/me/favorites?type=boards")).json()["items"]
        assert any(item["slug"] == f"b{suffix}" for item in visible_boards)
        assert (await ca.delete(f"/api/v1/me/thread-subscriptions/{thread}")).status_code == 204
        assert (await ca.delete(f"/api/v1/me/thread-subscriptions/{thread}")).status_code == 204
        assert (await ca.get("/api/v1/me/thread-subscriptions")).json()["items"] == []
        assert len((await ca.get("/api/v1/me/favorites?type=threads")).json()["items"]) == 1
        assert (await ca.delete(f"/api/v1/me/favorites/threads/{thread}")).status_code == 204
        assert (await ca.delete(f"/api/v1/me/favorites/threads/{thread}")).status_code == 204
        assert (await ca.delete(path)).status_code == 204
        assert (await ca.delete(path)).status_code == 204
        assert (await ca.get("/api/v1/me/notifications?cursor=invalid")).status_code == 422
        assert (await ca.get("/api/v1/me/notifications?limit=51")).status_code == 422
        assert (await ca.post("/api/v1/me/notifications/read-all")).status_code == 204
        async with pool.acquire() as db:
            await db.execute("DELETE FROM threads WHERE id=$1", thread)
            assert (
                await db.fetchval(
                    "SELECT count(*) FROM thread_subscriptions WHERE thread_id=$1", thread
                )
                == 0
            )
            assert await db.fetchval("SELECT count(*) FROM notifications WHERE user_id=$1", a) == 0
    finally:
        await ca.aclose()
        await cb.aclose()
        async with pool.acquire() as db:
            await db.execute("DELETE FROM threads WHERE id=$1", thread)
            await db.execute("DELETE FROM boards WHERE id=$1", board)
            await db.execute("DELETE FROM boards WHERE id=$1", board2)
            await db.execute("DELETE FROM users WHERE id=ANY($1::bigint[])", [a, b])
        await redis.aclose()
        await pool.close()


@pytest.mark.anyio
@pytest.mark.integration
async def test_concurrent_favorite_limits() -> None:
    from fastapi import HTTPException

    from app.services.account_features import AccountFeaturesService

    dsn, redis_url = os.getenv("TEST_DATABASE_URL"), os.getenv("TEST_REDIS_URL")
    if not dsn or not redis_url:
        pytest.skip("isolated TEST_DATABASE_URL and TEST_REDIS_URL required")
    if (
        urlsplit(dsn).hostname not in {"localhost", "127.0.0.1"}
        or urlsplit(dsn).path != "/stage9_test"
        or urlsplit(dsn).port != 55495
    ):
        pytest.fail("requires isolated stage9_test database on port 55495")
    if (
        urlsplit(redis_url).hostname not in {"localhost", "127.0.0.1"}
        or urlsplit(redis_url).port != 16401
    ):
        pytest.fail("requires isolated Redis on port 16401")
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=5)
    redis = Redis.from_url(redis_url, decode_responses=True)
    assert pool is not None
    suffix = secrets.token_hex(4)
    async with pool.acquire() as db:
        user = await db.fetchval(
            "INSERT INTO users(login,password_hash) VALUES($1,'x') RETURNING id", f"l{suffix}"
        )
        rows = await db.fetch(
            "INSERT INTO boards(slug,title) SELECT $1||i,'board' "
            "FROM generate_series(1,101) i RETURNING id,slug",
            f"l{suffix}",
        )
        board_ids = [r["id"] for r in rows]
        await db.execute(
            "INSERT INTO favorite_boards(user_id,board_id) SELECT $1,unnest($2::bigint[])",
            user,
            board_ids[:99],
        )
        threads = await db.fetch(
            "INSERT INTO threads(board_id,thread_number) "
            "SELECT $1,i FROM generate_series(1,501) i RETURNING id",
            board_ids[0],
        )
        thread_ids = [r["id"] for r in threads]
        await db.execute(
            "INSERT INTO favorite_threads(user_id,thread_id) SELECT $1,unnest($2::bigint[])",
            user,
            thread_ids[:499],
        )
        extra_rows = await db.fetch(
            "INSERT INTO users(login,password_hash) SELECT $1||i,'x' "
            "FROM generate_series(1,1001) i RETURNING id",
            f"s{suffix}",
        )
        extra_ids = [row["id"] for row in extra_rows]
        await db.execute(
            "INSERT INTO thread_subscriptions(user_id,thread_id) SELECT unnest($1::bigint[]),$2",
            extra_ids[:999],
            thread_ids[-1],
        )
    service = AccountFeaturesService(pool, redis)
    try:
        board_results = await asyncio.gather(
            *(service.put_board(user, "public", rows[i]["slug"]) for i in (99, 100)),
            return_exceptions=True,
        )
        thread_results = await asyncio.gather(
            *(service.put_thread(user, thread_ids[i], "threads") for i in (499, 500)),
            return_exceptions=True,
        )
        subscriber_results = await asyncio.gather(
            *(
                service.put_thread(account, thread_ids[-1], "subscriptions")
                for account in extra_ids[999:]
            ),
            return_exceptions=True,
        )
        for results in (board_results, thread_results, subscriber_results):
            assert sum(value is None for value in results) == 1
            assert (
                sum(
                    isinstance(value, HTTPException) and value.status_code == 409
                    for value in results
                )
                == 1
            )
        async with pool.acquire() as db:
            assert (
                await db.fetchval("SELECT count(*) FROM favorite_boards WHERE user_id=$1", user)
                == 100
            )
            assert (
                await db.fetchval("SELECT count(*) FROM favorite_threads WHERE user_id=$1", user)
                == 500
            )
            assert (
                await db.fetchval(
                    "SELECT count(*) FROM thread_subscriptions WHERE thread_id=$1", thread_ids[-1]
                )
                == 1000
            )
    finally:
        async with pool.acquire() as db:
            await db.execute("DELETE FROM threads WHERE id=ANY($1::bigint[])", thread_ids)
            await db.execute("DELETE FROM boards WHERE id=ANY($1::bigint[])", board_ids)
            await db.execute("DELETE FROM users WHERE id=$1", user)
            await db.execute("DELETE FROM users WHERE id=ANY($1::bigint[])", extra_ids)
        await redis.aclose()
        await pool.close()


@pytest.mark.anyio
@pytest.mark.integration
async def test_retention_and_bounded_cleanup() -> None:
    from app.repositories.account_features import cleanup_expired_notifications

    dsn = os.getenv("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("isolated TEST_DATABASE_URL required")
    target = urlsplit(dsn)
    if (
        target.hostname not in {"localhost", "127.0.0.1"}
        or target.path != "/stage9_test"
        or target.port != 55495
    ):
        pytest.fail("requires isolated stage9_test database")
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=3)
    assert pool is not None
    suffix = secrets.token_hex(4)
    async with pool.acquire() as db:
        user = await db.fetchval(
            "INSERT INTO users(login,password_hash) VALUES($1,'x') RETURNING id", f"r{suffix}"
        )
        board = await db.fetchval(
            "INSERT INTO boards(slug,title) VALUES($1,'retention') RETURNING id", f"r{suffix}"
        )
        thread = await db.fetchval(
            "INSERT INTO threads(board_id,thread_number) VALUES($1,1) RETURNING id", board
        )
        await db.execute("INSERT INTO posts(thread_id,body) VALUES($1,'op')", thread)
        await db.execute(
            "INSERT INTO thread_subscriptions(user_id,thread_id) VALUES($1,$2)", user, thread
        )
        posts = await db.fetch(
            "INSERT INTO posts(thread_id,body) SELECT $1,'old' "
            "FROM generate_series(1,1002) RETURNING id",
            thread,
        )
        ids = [row["id"] for row in posts]
        await db.execute(
            "INSERT INTO notifications(user_id,post_id) SELECT $1,unnest($2::bigint[])", user, ids
        )
        await db.execute(
            "INSERT INTO notification_reasons(notification_id,kind) "
            "SELECT id,'subscription' FROM notifications WHERE user_id=$1",
            user,
        )
    try:
        new = await ThreadsRepository(pool).create_post(
            thread_id=thread, author_name=None, body="new", reference_ids=[]
        )
        assert new is not None
        async with pool.acquire() as db:
            assert (
                await db.fetchval("SELECT count(*) FROM notifications WHERE user_id=$1", user)
                == 1000
            )
            assert await db.fetchval(
                "SELECT EXISTS(SELECT 1 FROM notifications WHERE user_id=$1 AND post_id=$2)",
                user,
                new.post.id,
            )
            await db.execute(
                "UPDATE notifications SET created_at=now()-interval '91 days' "
                "WHERE id IN (SELECT id FROM notifications WHERE user_id=$1 ORDER BY id LIMIT 3)",
                user,
            )
            assert await AccountFeaturesRepository(db).unread_count(user) == 997
            async with db.transaction():
                assert await cleanup_expired_notifications(db, 2) == 2
            assert (
                await db.fetchval("SELECT count(*) FROM notifications WHERE user_id=$1", user)
                == 998
            )
    finally:
        async with pool.acquire() as db:
            await db.execute("DELETE FROM threads WHERE id=$1", thread)
            await db.execute("DELETE FROM boards WHERE id=$1", board)
            await db.execute("DELETE FROM users WHERE id=$1", user)
        await pool.close()
