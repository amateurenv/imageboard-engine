"""жалобы на версии шапок именных досок"""

import asyncio
import os
import secrets
from datetime import UTC, datetime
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
from app.repositories.users import UserRecord, UsersRepository
from app.services import branding
from app.services.branding import BrandingFiles, banner_file


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_banner_reports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dsn, redis_url = os.getenv("TEST_DATABASE_URL"), os.getenv("TEST_REDIS_URL")
    if not dsn or not redis_url:
        pytest.skip("isolated TEST_DATABASE_URL and TEST_REDIS_URL required")
    database, cache = urlsplit(dsn), urlsplit(redis_url)
    if (
        database.hostname not in {"localhost", "127.0.0.1", "::1"}
        or "test" not in database.path
        or cache.hostname not in {"localhost", "127.0.0.1", "::1"}
    ):
        pytest.fail("isolated local services required")
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=8)
    assert pool is not None
    redis = Redis.from_url(redis_url, decode_responses=True)
    app.state.postgres_pool = pool
    app.state.redis_client = redis
    app.state.media_storage_root = tmp_path
    app.state.maintenance = Maintenance(tmp_path)
    app.state.site_settings = await load_site_settings(pool)
    suffix = secrets.token_hex(4)
    tokens = {role: secrets.token_urlsafe(32) for role in ("user", "moderator")}
    version = uuid4()
    async with pool.acquire() as db:
        users = {}
        for role, token in tokens.items():
            users[role] = await db.fetchval(
                "INSERT INTO users(login,password_hash,role) VALUES($1,'x',$2) RETURNING id",
                role[0] + suffix,
                role,
            )
            await db.execute(
                "INSERT INTO user_sessions(token_hash,user_id,expires_at) "
                "VALUES($1,$2,now()+interval '1 day')",
                hash_token(token),
                users[role],
            )
        slug = "b" + suffix
        board = await db.fetchval(
            "INSERT INTO boards(slug,title,board_type,owner_user_id,banner_version) "
            "VALUES($1,'test','profile',$2,$3) RETURNING id",
            slug,
            users["user"],
            version,
        )
    files = BrandingFiles(tmp_path)
    files.write(banner_file(board, version), b"old")
    transport = httpx.ASGITransport(
        app=app,
        raise_app_exceptions=False,
        client=(f"198.19.{secrets.randbelow(256)}.{secrets.randbelow(254) + 1}", 1234),
    )
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        body = {
            "target_type": "banner",
            "board_slug": slug,
            "banner_version": str(version),
            "reason": "spam",
        }
        guest = {"X-Report-Guest-Token": secrets.token_urlsafe(32)}
        assert (await client.post("/api/v1/reports", json=body, headers=guest)).status_code == 204
        assert (await client.post("/api/v1/reports", json=body, headers=guest)).status_code == 204
        client.cookies.set("session_token", tokens["user"])
        assert (await client.post("/api/v1/reports", json=body)).status_code == 403
        client.cookies.set("csrf_token", "csrf")
        headers = {"X-CSRF-Token": "csrf"}
        assert (await client.post("/api/v1/reports", json=body, headers=headers)).status_code == 204
        assert (await client.get("/api/v1/admin/reports")).status_code == 403
        async with pool.acquire() as db:
            await db.execute("UPDATE boards SET is_active=false WHERE id=$1", board)
        assert (await client.post("/api/v1/reports", json=body, headers=headers)).status_code == 404
        async with pool.acquire() as db:
            await db.execute("UPDATE boards SET is_active=true WHERE id=$1", board)
        client.cookies.set("session_token", tokens["moderator"])
        page = (
            await client.get(f"/api/v1/admin/reports?target_type=banner&board_id={board}")
        ).json()
        assert len(page["items"]) == 2
        item = page["items"][0]
        old_state = item["target_state"]
        monkeypatch.setattr(branding, "decode_banner", lambda data: b"new")
        owner = UserRecord(users["user"], "owner", "user", datetime.now(UTC))
        await branding.change_banner(pool, files, slug, owner, b"image", None)
        async with pool.acquire() as db:
            newer = await db.fetchval("SELECT banner_version FROM boards WHERE id=$1", board)
        path = f"/api/v1/admin/reports/{item['id']}/decision"
        decision = {"action": "delete", "reason": "reviewed", "expected": old_state}
        client.cookies.set("session_token", tokens["user"])
        assert (await client.post(path, json=decision, headers=headers)).status_code == 403
        client.cookies.set("session_token", tokens["moderator"])
        assert (await client.post(path, json=decision)).status_code == 403
        assert (await client.post(path, json=decision, headers=headers)).status_code == 409
        assert (await client.post("/api/v1/reports", json=body, headers=headers)).status_code == 404
        body["banner_version"] = str(newer)
        assert (await client.post("/api/v1/reports", json=body, headers=headers)).status_code == 204
        client.cookies.clear()
        assert (await client.post("/api/v1/reports", json=body, headers=guest)).status_code == 204
        client.cookies.set("session_token", tokens["moderator"])
        client.cookies.set("csrf_token", "csrf")
        page = (
            await client.get(f"/api/v1/admin/reports?target_type=banner&board_id={board}")
        ).json()
        old = page["items"][:2]
        assert all(not row["target_state"]["exists"] for row in old)
        assert all(str(newer) == row["target_state"]["banner_version"] for row in old)
        for row, action in zip(old, ("dismiss", "close"), strict=True):
            response = await client.post(
                f"/api/v1/admin/reports/{row['id']}/decision",
                headers=headers,
                json={"action": action, "reason": "reviewed", "expected": row["target_state"]},
            )
            assert response.status_code == 204
        current = page["items"][-2]
        decision["expected"] = current["target_state"]
        path = f"/api/v1/admin/reports/{current['id']}/decision"
        original = UsersRepository.log_moderation_in_transaction

        async def fail(*args: object, **kwargs: object) -> None:
            raise RuntimeError("audit failed")

        monkeypatch.setattr(UsersRepository, "log_moderation_in_transaction", fail)
        assert (await client.post(path, json=decision, headers=headers)).status_code == 500
        async with pool.acquire() as db:
            assert (
                await db.fetchval("SELECT banner_version FROM boards WHERE id=$1", board) == newer
            )
        assert files.read(banner_file(board, newer)) == b"new"
        monkeypatch.setattr(UsersRepository, "log_moderation_in_transaction", original)
        paths = [f"/api/v1/admin/reports/{row['id']}/decision" for row in page["items"][-2:]]
        results = await asyncio.gather(
            *(client.post(p, json=decision, headers=headers) for p in paths)
        )
        assert sorted(result.status_code for result in results) == [204, 409]
        async with pool.acquire() as db:
            assert await db.fetchval("SELECT banner_version FROM boards WHERE id=$1", board) is None
            audit = await db.fetchval(
                "SELECT metadata FROM moderation_log WHERE action='report_decision' "
                "AND target_id=ANY($1::bigint[])",
                [row["id"] for row in page["items"][-2:]],
            )
            assert str(newer) in audit
            assert (
                await db.fetchval(
                    "SELECT count(*) FROM moderation_log WHERE action='delete_board_banner' "
                    "AND target_id=$1",
                    board,
                )
                == 1
            )
        assert (await client.post("/api/v1/reports", json=body, headers=headers)).status_code == 404
        await branding.change_banner(pool, files, slug, owner, b"image", None)
        async with pool.acquire() as db:
            race_version = await db.fetchval("SELECT banner_version FROM boards WHERE id=$1", board)
        body["banner_version"] = str(race_version)
        assert (await client.post("/api/v1/reports", json=body, headers=headers)).status_code == 204
        race_page = (
            await client.get(f"/api/v1/admin/reports?target_type=banner&board_id={board}")
        ).json()
        race = race_page["items"][-1]
        _, response = await asyncio.gather(
            branding.change_banner(pool, files, slug, owner, b"image", None),
            client.post(
                f"/api/v1/admin/reports/{race['id']}/decision",
                headers=headers,
                json={"action": "delete", "reason": "reviewed", "expected": race["target_state"]},
            ),
        )
        assert response.status_code in {204, 409}
        async with pool.acquire() as db:
            final_version = await db.fetchval(
                "SELECT banner_version FROM boards WHERE id=$1", board
            )
        assert final_version is not None and final_version != race_version
        assert files.read(banner_file(board, final_version)) == b"new"
    await redis.aclose()
    await pool.close()
