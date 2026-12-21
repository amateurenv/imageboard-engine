import asyncio
from datetime import UTC, datetime, timedelta

import pytest
import test_publication_history as history_helpers
from test_publication_history import board, publish

from app.repositories import statistics as statistics_repository
from app.repositories.boards import BoardsRepository
from app.repositories.publication_history import prune_publication_facts
from app.services.statistics import StatisticsService
from scripts import migrate

history_db = history_helpers.history_db


@pytest.fixture
def anyio_backend():
    return "asyncio"


async def global_settings(pool, value):
    import json
    await pool.execute(
        "UPDATE site_settings SET value=value || $1::jsonb WHERE key='statistics'",
        json.dumps(value),
    )


async def overrides(pool, identity, value):
    import json
    await pool.execute(
        "UPDATE boards SET statistics_overrides=$2::jsonb WHERE id=$1", identity, json.dumps(value),
    )


@pytest.mark.anyio
async def test_public_board_rates_batch_history_cache_and_route(history_db):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from app.api.dependencies import get_postgres_pool
    from app.api.v1.statistics import router

    _, pool, run = history_db
    await run()
    first = await board(pool, "rates")
    empty = await board(pool, "empty")
    owner = await pool.fetchval(
        "INSERT INTO users (login,password_hash,role) "
        "VALUES ('rateowner','unused','user') RETURNING id",
    )
    await pool.execute(
        "INSERT INTO boards (slug,title,board_type,owner_user_id) "
        "VALUES ('personal','Personal','profile',$1)", owner,
    )
    published = await publish(pool, first)
    await pool.execute("DELETE FROM threads WHERE id=$1", published.thread.id)
    await overrides(pool, first, {"activity_window_hours": 1})
    service = StatisticsService(pool)
    result = await service.public_board_rates()
    items = {item["slug"]: item for item in result["items"]}
    assert items["rates"]["posts_per_hour"] == 1
    assert items["rates"]["window_hours"] == 1
    assert items["empty"]["posts_per_hour"] == 0
    assert await pool.fetchval("SELECT count(*) FROM posts") == 0
    assert await pool.fetchval("SELECT count(*) FROM statistics_snapshots") == 1
    assert await service.public_board_rates() == result
    assert (await service.get("rates"))["posts_per_hour"] == 1
    await global_settings(pool, {"show_speed": False})
    masked = await service.public_board_rates()
    assert all(item["posts_per_hour"] is None for item in masked["items"])
    await overrides(pool, first, {"show_speed": True, "activity_window_hours": 1})
    assert (await service.public_board_rates())["items"][0]["posts_per_hour"] == 1
    await pool.execute("UPDATE boards SET is_active=false WHERE id=$1", first)
    assert [item["slug"] for item in (await service.public_board_rates())["items"]] == ["empty"]
    await pool.execute(
        "UPDATE publication_history_state SET journal_retained_from=now()-interval '30 minutes'",
    )
    await global_settings(pool, {"show_speed": True})
    assert (await service.public_board_rates())["items"][0]["posts_per_hour"] is None
    await pool.execute("UPDATE boards SET is_active=false WHERE id=$1", empty)
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[get_postgres_pool] = lambda: pool
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/v1/site/board-posting-rates")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert response.json()["items"] == []


@pytest.mark.anyio
async def test_statistics_periods_visibility_and_access(history_db):
    _, pool, run = history_db
    await run()
    first = await board(pool, "first")
    second = await board(pool, "second")
    one = await publish(pool, first)
    two = await publish(pool, second)
    await pool.execute(
        "INSERT INTO posts (thread_id,created_at) VALUES ($1,now()-interval '2 hours'),"
        "($1,now()-interval '30 hours')", one.thread.id,
    )
    await pool.execute("UPDATE posts SET is_hidden=true WHERE thread_id=$1", one.thread.id)
    await pool.execute("DELETE FROM threads WHERE id=$1", two.thread.id)
    service = StatisticsService(pool)
    result = await service.get()
    assert result["historical_posts"] == 4 and result["activity_posts"] == 3
    assert result["board_count"] == 2 and result["window_hours"] == 24
    for hours, expected in [(1, 1), (24, 2), (168, 3)]:
        await overrides(pool, first, {"activity_window_hours": hours})
        local = await service.get("first")
        assert local["activity_posts"] == expected
        assert local["posts_per_hour"] == expected/hours
        assert (await service.get())["window_hours"] == 24
    await global_settings(pool, {"activity_window_hours": 17, "show_historical": False,
                                 "show_speed": False})
    await overrides(pool, first, {})
    local = await service.get("first")
    assert local["window_hours"] == 17 and local["historical_posts"] is None
    assert local["posts_per_hour"] is None and local["activity_posts"] == 2
    await overrides(pool, first, {"show_historical": True, "show_speed": True})
    assert (await service.get("first"))["historical_posts"] == 3
    await pool.execute("UPDATE boards SET is_active=false WHERE id=$1", first)
    assert await service.get("first") is None
    assert (await service.get())["board_count"] == 1
    await pool.execute("UPDATE boards SET is_active=true WHERE id=$1", first)
    assert (await service.get("first"))["historical_posts"] == 3
    await BoardsRepository(pool).delete_board_with_threads("first")
    replacement = await board(pool, "first")
    assert replacement != first
    assert (await service.get("first"))["historical_posts"] is None
    await overrides(pool, replacement, {"show_historical": True})
    assert (await service.get("first"))["historical_posts"] == 0


@pytest.mark.anyio
async def test_statistics_completeness_and_exact_boundaries(history_db, monkeypatch):
    _, pool, run = history_db
    await run()
    identity = await board(pool)
    creation = await publish(pool, identity)
    stamp = datetime.now(UTC)
    await pool.execute("DELETE FROM posts")
    for instant in [stamp-timedelta(hours=24, microseconds=1), stamp-timedelta(hours=24),
                    stamp-timedelta(microseconds=1), stamp, stamp+timedelta(microseconds=1)]:
        await pool.execute("INSERT INTO posts (thread_id,created_at) VALUES ($1,$2)",
                           creation.thread.id, instant)
    await pool.execute("DELETE FROM publication_history_facts WHERE post_id=$1", creation.post.id)
    monkeypatch.setattr(statistics_repository, "AGGREGATE_SQL",
                        statistics_repository.AGGREGATE_SQL.replace(
                            "statement_timestamp()", f"TIMESTAMPTZ '{stamp.isoformat()}'"))
    service = StatisticsService(pool)
    result = await service.get()
    assert result["activity_posts"] == 2 and not result["activity_complete"]
    assert not result["history_complete"] and result["historical_posts"] == 6
    await pool.execute(
        "UPDATE publication_history_state SET tracking_started_at=$1, "
        "journal_retained_from=$2", stamp-timedelta(hours=200), stamp-timedelta(hours=168),
    )
    await pool.execute("DELETE FROM statistics_snapshots")
    assert (await service.get())["activity_complete"]
    await pool.execute("UPDATE publication_history_state SET journal_retained_from=$1", stamp)
    await pool.execute("DELETE FROM statistics_snapshots")
    result = await service.get()
    assert result["activity_posts"] is None and result["posts_per_hour"] is None
    assert not result["activity_complete"]


@pytest.mark.anyio
@pytest.mark.parametrize("history_db", ["fresh"], indirect=True)
async def test_statistics_cache_ttl_concurrency_and_cleanup(history_db):
    _, pool, run = history_db
    await run()
    identity = await board(pool)
    await publish(pool, identity)
    service = StatisticsService(pool)
    results = await asyncio.gather(*(service.get() for _ in range(12)))
    assert len({result["as_of"] for result in results}) == 1
    assert results[0]["history_complete"] and results[0]["activity_complete"]
    await publish(pool, identity)
    assert (await service.get())["historical_posts"] == 1
    await pool.execute("UPDATE statistics_snapshots SET expires_at=now()-interval '1 second'")
    assert (await service.get())["historical_posts"] == 2
    cutoff = datetime.now(UTC)-timedelta(hours=169)
    thread_id = await pool.fetchval("SELECT id FROM threads LIMIT 1")
    await pool.execute(
        "INSERT INTO posts (thread_id,created_at) VALUES ($1,$2)",
        thread_id, cutoff-timedelta(hours=1),
    )
    await pool.execute("UPDATE statistics_snapshots SET expires_at=now()-interval '1 second'")
    snapshot, deleted = await asyncio.gather(
        service.get(), prune_publication_facts(pool, before=cutoff)
    )
    assert deleted == 1 and snapshot["historical_posts"] == 3
    assert (await service.get())["activity_posts"] == 2


@pytest.mark.anyio
async def test_statistics_invalidation_race(history_db, monkeypatch):
    _, pool, run = history_db
    await run()
    identity = await board(pool)
    await publish(pool, identity)
    reached, release = asyncio.Event(), asyncio.Event()
    original = statistics_repository.StatisticsRepository.snapshot

    async def hold(self, connection, board_id, hours):
        result = await original(self, connection, board_id, hours)
        reached.set()
        await release.wait()
        return result

    monkeypatch.setattr(statistics_repository.StatisticsRepository, "snapshot", hold)
    reader = asyncio.create_task(StatisticsService(pool).get())
    await asyncio.wait_for(reached.wait(), timeout=10)
    writer = asyncio.create_task(pool.execute(
        "UPDATE boards SET is_active=false WHERE id=$1", identity
    ))
    try:
        await asyncio.sleep(.05)
        assert not writer.done()
    finally:
        release.set()
    await asyncio.wait_for(asyncio.gather(reader, writer), timeout=10)
    assert await pool.fetchval("SELECT count(*) FROM statistics_snapshots") == 0
    assert (await StatisticsService(pool).get())["historical_posts"] == 0
    async with pool.acquire() as connection:
        transaction = connection.transaction()
        await transaction.start()
        await connection.execute(
            "UPDATE site_settings SET value=value || '{\"show_historical\":false}'::jsonb "
            "WHERE key='statistics'"
        )
        waiting = asyncio.create_task(StatisticsService(pool).get())
        try:
            await asyncio.sleep(.05)
            assert not waiting.done()
        finally:
            await transaction.commit()
        result = await asyncio.wait_for(waiting, timeout=10)
        assert result["historical_posts"] is None


@pytest.mark.anyio
async def test_statistics_upgrade_031_preserves_history(history_db):
    connection, pool, run = history_db
    path = migrate.MIGRATIONS_DIR / "031_publication_history.sql"
    async with connection.transaction():
        await connection.execute(path.read_text())
        await connection.execute(
            "INSERT INTO schema_migrations(migration_id,checksum) VALUES ($1,$2)",
            path.stem, migrate.get_checksum(path),
        )
    identity = await board(pool)
    await publish(pool, identity)
    await global_settings(pool, {"activity_window_hours": 7})
    history = await pool.fetchrow("SELECT * FROM board_publication_history")
    await run()
    await run()
    assert await pool.fetchrow("SELECT * FROM board_publication_history") == history
    assert (await StatisticsService(pool).get())["window_hours"] == 7


@pytest.mark.anyio
async def test_statistics_does_not_cache_overdue_calculation(history_db, monkeypatch):
    _, pool, run = history_db
    await run()
    monkeypatch.setattr(statistics_repository, "AGGREGATE_SQL",
                        statistics_repository.AGGREGATE_SQL.replace(
                            "statement_timestamp()", "statement_timestamp()-interval '61 seconds'"))
    with pytest.raises(TimeoutError):
        await StatisticsService(pool).get()
    assert await pool.fetchval("SELECT count(*) FROM statistics_snapshots") == 0
