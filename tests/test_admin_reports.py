"""интеграционные проверки очереди и решений по жалобам"""

import asyncio
import os
import secrets
import shutil
from pathlib import Path
from urllib.parse import urlsplit

import asyncpg
import httpx
import pytest
from redis.asyncio import Redis

from app.core.maintenance import Maintenance
from app.core.security import hash_token
from app.core.site_settings_repository import load_site_settings
from app.main import app
from app.repositories.users import UsersRepository


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_admin_reports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dsn, redis_url = os.getenv("TEST_DATABASE_URL"), os.getenv("TEST_REDIS_URL")
    if not dsn or not redis_url:
        pytest.skip("isolated TEST_DATABASE_URL and TEST_REDIS_URL required")
    if (
        urlsplit(dsn).hostname not in {"localhost", "127.0.0.1", "::1"}
        or "test" not in urlsplit(dsn).path
        or urlsplit(redis_url).hostname not in {"localhost", "127.0.0.1", "::1"}
    ):
        pytest.fail("isolated local services required")
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=12)
    assert pool is not None
    redis = Redis.from_url(redis_url, decode_responses=True)
    app.state.postgres_pool = pool
    app.state.redis_client = redis
    app.state.maintenance = Maintenance(tmp_path)
    app.state.site_settings = await load_site_settings(pool)
    suffix = secrets.token_hex(4)
    tokens = {role: secrets.token_urlsafe(32) for role in ("user", "moderator", "admin", "owner")}
    async with pool.acquire() as db:
        users = {}
        for role, token in tokens.items():
            user = await db.fetchval(
                "INSERT INTO users(login,password_hash,role) VALUES($1,'x',$2) RETURNING id",
                f"{role[0]}{suffix}",
                role,
            )
            users[role] = user
            await db.execute(
                "INSERT INTO user_sessions(token_hash,user_id,expires_at) "
                "VALUES($1,$2,now()+interval '1 day')",
                hash_token(token),
                user,
            )
        board = await db.fetchval(
            "INSERT INTO boards(slug,title,board_type,owner_user_id) "
            "VALUES($1,'test','profile',$2) RETURNING id",
            f"b{suffix}",
            users["user"],
        )
        thread = await db.fetchval(
            "INSERT INTO threads(board_id,thread_number) VALUES($1,1) RETURNING id",
            board,
        )
        await db.execute("INSERT INTO posts(thread_id,body) VALUES($1,'opening')", thread)
        post = await db.fetchval(
            "INSERT INTO posts(thread_id,body,author_user_id) "
            "VALUES($1,'hidden body',$2) RETURNING id",
            thread,
            users["user"],
        )
        media_key = secrets.token_urlsafe(32)
        media = await db.fetchval(
            "INSERT INTO media(post_id,path,size,mime_type,public_key) "
            "VALUES($1,$2,1,'image/jpeg',$3) RETURNING id",
            post,
            f"quarantine/{suffix}",
            media_key,
        )
        await db.execute(
            "UPDATE media SET processing_state='ready',display_path=$2,preview_path=$3 WHERE id=$1",
            media,
            f"display/{media}.webp",
            f"previews/{media}.webp",
        )
        reports = []
        for kind, target, reason in [
            ("post", post, "spam"),
            ("thread", thread, "other"),
            ("post", post, "other"),
            ("thread", thread, "spam"),
        ]:
            reports.append(
                await db.fetchval(
                    "INSERT INTO reports(target_type,target_id,board_id,thread_id,"
                    "reason,guest_token_hash) "
                    "VALUES($1,$2,$3,$4,$5,$6) RETURNING id",
                    kind,
                    target,
                    board,
                    thread,
                    reason,
                    secrets.token_hex(32),
                )
            )
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:

        async def auth(role: str) -> None:
            client.cookies.set("session_token", tokens[role])
            client.cookies.set("csrf_token", "csrf")

        assert (await client.get("/api/v1/admin/reports")).status_code == 401
        await auth("user")
        assert (await client.get("/api/v1/admin/reports")).status_code == 403
        forbidden = {
            "action": "close",
            "reason": "x",
            "expected": {
                "exists": False,
                "hidden": None,
                "thread_hidden": None,
                "locked": None,
                "board_active": None,
            },
        }
        assert (
            await client.post(
                f"/api/v1/admin/reports/{reports[0]}/decision",
                json=forbidden,
                headers={"X-CSRF-Token": "csrf"},
            )
        ).status_code == 403
        client.cookies.set("session_token", "invalid")
        assert (await client.get("/api/v1/admin/reports")).status_code == 401
        assert (
            await client.post(
                f"/api/v1/admin/reports/{reports[0]}/decision",
                json=forbidden,
                headers={"X-CSRF-Token": "csrf"},
            )
        ).status_code == 401
        for role in ("moderator", "admin", "owner"):
            await auth(role)
            assert (await client.get("/api/v1/admin/reports")).status_code == 200
        await auth("moderator")
        url = f"/api/v1/admin/reports?board_id={board}&limit=2"
        first = (await client.get(url)).json()
        assert len(first["items"]) == 2 and first["next_cursor"]
        second = (await client.get(url + "&cursor=" + first["next_cursor"])).json()
        assert [x["id"] for x in first["items"] + second["items"]] == reports
        assert (
            await client.get(url + "&reason=spam&cursor=" + first["next_cursor"])
        ).status_code == 422
        filtered = (await client.get(url + "&reason=spam&target_type=post")).json()
        assert [x["id"] for x in filtered["items"]] == [reports[0]]
        item = first["items"][0]
        assert "author_user_id" not in str(item) and "guest_token_hash" not in str(item)
        decision = {"action": "hide", "reason": "rule violation", "expected": item["target_state"]}
        assert (
            await client.post(f"/api/v1/admin/reports/{reports[0]}/decision", json=decision)
        ).status_code == 403
        headers = {"X-CSRF-Token": "csrf"}
        async with pool.acquire() as db:
            outbox_before = await db.fetchval(
                "SELECT count(*) FROM realtime_outbox WHERE thread_id=$1", thread
            )
        responses = await asyncio.gather(
            *(
                client.post(
                    f"/api/v1/admin/reports/{reports[0]}/decision", json=decision, headers=headers
                )
                for _ in range(2)
            )
        )
        assert sorted(r.status_code for r in responses) == [204, 409]
        async with pool.acquire() as db:
            assert (
                await db.fetchval("SELECT count(*) FROM realtime_outbox WHERE thread_id=$1", thread)
                == outbox_before + 1
            )
        page = (await client.get(url + "&target_type=post")).json()
        hidden = page["items"][0]
        assert hidden["id"] == reports[2] and hidden["target_state"]["hidden"]
        assert hidden["content"]["body"] == "hidden body"
        assert hidden["content"]["media_keys"] == [media_key]
        protected = f"/api/v1/admin/reports/{reports[2]}/media/{media_key}/display"
        response = await client.get(protected)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert response.headers["x-accel-redirect"] == f"/_imageboard_media/display/{media}.webp"
        assert (await client.get(f"/media/{media_key}/display")).status_code == 404
        assert (
            await client.get(f"/api/v1/admin/reports/{reports[1]}/media/{media_key}/display")
        ).status_code == 404
        nginx = shutil.which("nginx")
        if nginx:
            from test_http_integration import nginx_client

            media_root = tmp_path / "media"
            (media_root / "display").mkdir(parents=True)
            (media_root / "display" / f"{media}.webp").write_bytes(b"review-media")
            async with nginx_client(nginx, media_root, tmp_path) as proxy:
                proxy.cookies.set("session_token", tokens["moderator"])
                served = await proxy.get(protected)
                assert served.status_code == 200 and served.content == b"review-media"
                assert "no-store" in served.headers.get("cache-control", "")
                assert (await proxy.get(f"/media/{media_key}/display")).status_code == 404
        await auth("user")
        assert (await client.get(protected)).status_code == 403
        await auth("moderator")
        restore = {"action": "restore", "reason": "reviewed", "expected": hidden["target_state"]}
        async with pool.acquire() as db, db.transaction():
            await db.fetchrow("SELECT id FROM threads WHERE id=$1 FOR UPDATE", thread)
            blocked = await asyncio.wait_for(
                client.post(
                    f"/api/v1/admin/reports/{reports[2]}/decision", json=restore, headers=headers
                ),
                timeout=2,
            )
            assert blocked.status_code == 409
        original_log = UsersRepository.log_moderation_in_transaction

        async def fail_log(*args: object, **kwargs: object) -> None:
            raise RuntimeError("audit failed")

        monkeypatch.setattr(UsersRepository, "log_moderation_in_transaction", fail_log)
        assert (
            await client.post(
                f"/api/v1/admin/reports/{reports[2]}/decision", json=restore, headers=headers
            )
        ).status_code == 500
        async with pool.acquire() as db:
            assert await db.fetchval("SELECT is_hidden FROM posts WHERE id=$1", post)
            assert await db.fetchval("SELECT status FROM reports WHERE id=$1", reports[2]) == "open"
        monkeypatch.setattr(UsersRepository, "log_moderation_in_transaction", original_log)
        assert (
            await client.post(
                f"/api/v1/admin/reports/{reports[2]}/decision", json=restore, headers=headers
            )
        ).status_code == 204
        remaining = (await client.get(url)).json()["items"]
        stale = remaining[0]["target_state"]
        lock = {"action": "lock", "reason": "reviewed", "expected": stale}
        competing = await asyncio.gather(
            *(
                client.post(f"/api/v1/admin/reports/{report}/decision", json=lock, headers=headers)
                for report in reports[1::2]
            )
        )
        assert sorted(r.status_code for r in competing) == [204, 409]
        outstanding = (await client.get(url)).json()["items"][0]
        assert outstanding["target_state"]["locked"]
        dismiss = {
            "action": "dismiss",
            "reason": "no violation",
            "expected": outstanding["target_state"],
        }
        assert (
            await client.post(
                f"/api/v1/admin/reports/{outstanding['id']}/decision", json=dismiss, headers=headers
            )
        ).status_code == 204
        dismissed_page = await client.get(
            f"/api/v1/admin/reports?board_id={board}&status=dismissed"
        )
        assert [item["id"] for item in dismissed_page.json()["items"]] == [outstanding["id"]]
        async with pool.acquire() as db:
            assert (
                await db.fetchval("SELECT count(*) FROM realtime_outbox WHERE thread_id=$1", thread)
                > 0
            )
            assert (
                await db.fetchval(
                    "SELECT count(*) FROM moderation_log WHERE action='report_decision' "
                    "AND target_id=ANY($1::bigint[])",
                    reports,
                )
                == 4
            )
            extra = []
            for kind, target in (
                [("thread", thread)] * 4 + [("post", post)] * 2 + [("thread", thread)] * 2
            ):
                extra.append(
                    await db.fetchval(
                        "INSERT INTO reports(target_type,target_id,board_id,thread_id,"
                        "reason,guest_token_hash) "
                        "VALUES($1,$2,$3,$4,'other',$5) RETURNING id",
                        kind,
                        target,
                        board,
                        thread,
                        secrets.token_hex(32),
                    )
                )

        async def open_item(report_id: int) -> dict:
            data = (await client.get(f"/api/v1/admin/reports?board_id={board}&limit=50")).json()
            return next(item for item in data["items"] if item["id"] == report_id)

        async def submit(report_id: int, action: str, expected: dict) -> int:
            result = await client.post(
                f"/api/v1/admin/reports/{report_id}/decision",
                headers=headers,
                json={"action": action, "reason": "reviewed", "expected": expected},
            )
            return result.status_code

        state = (await open_item(extra[0]))["target_state"]
        assert (
            await client.patch(
                f"/api/v1/profiles/b{suffix}/threads/{thread}",
                json={"is_hidden": True},
                headers=headers,
            )
        ).status_code == 200
        assert await submit(extra[0], "hide", state) == 409
        hidden_thread = await open_item(extra[0])
        assert (
            hidden_thread["target_state"]["hidden"]
            and hidden_thread["content"]["body"] == "opening"
        )
        assert await submit(extra[0], "restore", hidden_thread["target_state"]) == 204
        assert await submit(extra[1], "hide", (await open_item(extra[1]))["target_state"]) == 204
        assert await submit(extra[2], "restore", (await open_item(extra[2]))["target_state"]) == 204
        assert await submit(extra[3], "close", (await open_item(extra[3]))["target_state"]) == 204
        old_post_state = (await open_item(extra[4]))["target_state"]
        assert (
            await client.delete(f"/api/v1/admin/posts/{post}", headers=headers)
        ).status_code == 204
        assert await submit(extra[4], "delete", old_post_state) == 409
        removed = await open_item(extra[4])
        assert removed["target_state"]["exists"] is False and removed["content"] is None
        assert await submit(extra[4], "close", removed["target_state"]) == 204
        async with pool.acquire() as db:
            another = await db.fetchval(
                "INSERT INTO posts(thread_id,body) VALUES($1,'another') RETURNING id",
                thread,
            )
            await db.execute("UPDATE reports SET target_id=$1 WHERE id=$2", another, extra[5])
            media_path = f"quarantine/{suffix}.jpg"
            await db.execute(
                "INSERT INTO media(post_id,path,size,mime_type) VALUES($1,$2,1,'image/jpeg')",
                another,
                media_path,
            )
        delete_state = (await open_item(extra[5]))["target_state"]
        monkeypatch.setattr(UsersRepository, "log_moderation_in_transaction", fail_log)
        assert await submit(extra[5], "delete", delete_state) == 500
        async with pool.acquire() as db:
            assert await db.fetchval("SELECT EXISTS(SELECT 1 FROM posts WHERE id=$1)", another)
            assert not await db.fetchval(
                "SELECT EXISTS(SELECT 1 FROM media_cleanup_tasks WHERE relative_path=$1)",
                media_path,
            )
        monkeypatch.setattr(UsersRepository, "log_moderation_in_transaction", original_log)
        assert await submit(extra[5], "delete", delete_state) == 204
        async with pool.acquire() as db:
            assert await db.fetchval(
                "SELECT EXISTS(SELECT 1 FROM media_cleanup_tasks WHERE relative_path=$1)",
                media_path,
            )
        assert await submit(extra[6], "delete", (await open_item(extra[6]))["target_state"]) == 204
        removed_thread = await open_item(extra[7])
        assert not removed_thread["target_state"]["exists"] and removed_thread["content"] is None
        assert await submit(extra[7], "close", removed_thread["target_state"]) == 204
        async with pool.acquire() as db:
            race_thread = await db.fetchval(
                "INSERT INTO threads(board_id,thread_number) VALUES($1,2) RETURNING id",
                board,
            )
            await db.execute("INSERT INTO posts(thread_id,body) VALUES($1,'race')", race_thread)
            race_reports = []
            for _ in range(2):
                race_reports.append(
                    await db.fetchval(
                        "INSERT INTO reports(target_type,target_id,board_id,thread_id,"
                        "reason,guest_token_hash) "
                        "VALUES('thread',$1,$2,$1,'spam',$3) RETURNING id",
                        race_thread,
                        board,
                        secrets.token_hex(32),
                    )
                )
        race_state = (await open_item(race_reports[0]))["target_state"]
        existing, resolution = await asyncio.gather(
            client.patch(
                f"/api/v1/profiles/b{suffix}/threads/{race_thread}",
                json={"is_hidden": True},
                headers=headers,
            ),
            submit(race_reports[0], "hide", race_state),
        )
        assert existing.status_code == 200 and resolution in {204, 409}
        async with pool.acquire() as db:
            assert await db.fetchval("SELECT is_hidden FROM threads WHERE id=$1", race_thread)
        delete_race_state = (await open_item(race_reports[1]))["target_state"]
        existing, resolution = await asyncio.gather(
            client.delete(f"/api/v1/admin/threads/{race_thread}", headers=headers),
            submit(race_reports[1], "delete", delete_race_state),
        )
        assert existing.status_code == 204 and resolution in {204, 409}
        async with pool.acquire() as db:
            assert not await db.fetchval(
                "SELECT EXISTS(SELECT 1 FROM threads WHERE id=$1)", race_thread
            )
    await redis.aclose()
    await pool.close()
