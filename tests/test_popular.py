import json
from datetime import UTC, datetime, timedelta

import pytest
import test_publication_history as history_helpers
from test_publication_history import board, publish

from app.repositories.media_delivery import MediaDeliveryRepository
from app.repositories.popular import POPULAR_SQL, ranked_threads
from app.services.media_delivery import MediaDeliveryService
from app.services.popular import PopularService

history_db = history_helpers.history_db


@pytest.fixture
def anyio_backend():
    return "asyncio"


async def reply(pool, thread_id, stamp, hidden=False):
    return await pool.fetchval(
        "INSERT INTO posts(thread_id,body,created_at,is_hidden) "
        "VALUES($1,'reply',$2,$3) RETURNING id",
        thread_id, stamp, hidden,
    )


async def config(pool, values):
    await pool.execute(
        "INSERT INTO site_settings(key,value) VALUES ('popular',$1::jsonb) "
        "ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value", json.dumps(values),
    )


@pytest.mark.anyio
async def test_popular_ranking_and_ties(history_db):
    _, pool, run = history_db
    await run()
    identity = await board(pool)
    items = [await publish(pool, identity) for _ in range(5)]
    stamp = datetime.now(UTC)
    for index, count in enumerate([3, 2, 2, 2, 0]):
        for _ in range(count):
            await reply(pool, items[index].thread.id,
                        stamp-timedelta(minutes=1 if index == 3 else 5))
    await pool.execute("UPDATE threads SET is_locked=true WHERE id=$1", items[3].thread.id)
    result = await PopularService(pool).get()
    assert [item.id for item in result.items] == [
        items[index].thread.id for index in [0, 3, 2, 1]
    ]
    assert [item.reply_count for item in result.items] == [3, 2, 2, 2]
    assert result.window_hours == 24 and result.enabled
    assert all(item.canonical_url.startswith("/history/") for item in result.items)
    await config(pool, {"limit": 1})
    assert len((await PopularService(pool).get()).items) == 1
    await config(pool, {"enabled": False})
    assert (await PopularService(pool).get()).items == []


@pytest.mark.anyio
async def test_popular_visibility_and_excerpt(history_db):
    _, pool, run = history_db
    await run()
    identity = await board(pool)
    thread = await publish(pool, identity)
    await pool.execute("UPDATE posts SET body='[spoiler]secret[/spoiler]<script>text</script>' "
                       "WHERE id=$1", thread.post.id)
    post = await reply(pool, thread.thread.id, datetime.now(UTC)-timedelta(seconds=1))
    service = PopularService(pool)
    assert (await service.get()).items[0].excerpt == "<script>text</script>"
    for sql, args in [
        ("UPDATE posts SET is_hidden=true WHERE id=$1", (post,)),
        ("UPDATE posts SET is_hidden=false WHERE id=$1", (post,)),
        ("UPDATE posts SET is_hidden=true WHERE id=$1", (thread.post.id,)),
        ("UPDATE posts SET is_hidden=false WHERE id=$1", (thread.post.id,)),
        ("UPDATE threads SET is_archived=true WHERE id=$1", (thread.thread.id,)),
        ("UPDATE threads SET is_archived=false WHERE id=$1", (thread.thread.id,)),
        ("UPDATE threads SET is_hidden=true WHERE id=$1", (thread.thread.id,)),
        ("UPDATE threads SET is_hidden=false WHERE id=$1", (thread.thread.id,)),
        ("UPDATE boards SET is_active=false WHERE id=$1", (identity,)),
        ("UPDATE boards SET is_active=true WHERE id=$1", (identity,)),
    ]:
        await pool.execute(sql, *args)
        expected = "is_hidden=false" in sql or "is_archived=false" in sql or "is_active=true" in sql
        assert bool((await service.get()).items) == expected
    await pool.execute("DELETE FROM posts WHERE id=$1", post)
    assert not (await service.get()).items
    user = await pool.fetchval(
        "INSERT INTO users(login,password_hash,role) VALUES('person','unused','user') RETURNING id"
    )
    personal = await pool.fetchval(
        "INSERT INTO boards(slug,title,board_type,owner_user_id) "
        "VALUES('person','Person','profile',$1) RETURNING id", user,
    )
    created = await publish(pool, personal)
    await reply(pool, created.thread.id, datetime.now(UTC)-timedelta(seconds=1))
    assert not (await service.get()).items


@pytest.mark.anyio
async def test_popular_time_boundaries_and_period(history_db):
    _, pool, run = history_db
    await run()
    identity = await board(pool)
    thread = await publish(pool, identity)
    stamp = datetime.now(UTC)
    for instant in [stamp-timedelta(hours=17, microseconds=1), stamp-timedelta(hours=17),
                    stamp-timedelta(seconds=1), stamp]:
        await reply(pool, thread.thread.id, instant)
    async with pool.acquire() as connection:
        rows = await ranked_threads(connection, stamp, 17, 6)
    assert rows[0]["reply_count"] == 2
    await pool.execute(
        "UPDATE site_settings SET value='{\"activity_window_hours\":17}' WHERE key='statistics'"
    )
    assert (await PopularService(pool).get()).window_hours == 17
    await pool.execute(
        "UPDATE boards SET statistics_overrides='{\"activity_window_hours\":1}' WHERE id=$1",
        identity,
    )
    assert (await PopularService(pool).get()).window_hours == 17


@pytest.mark.anyio
async def test_popular_ready_media(history_db):
    _, pool, run = history_db
    await run()
    identity = await board(pool)
    thread = await publish(pool, identity)
    await reply(pool, thread.thread.id, datetime.now(UTC)-timedelta(seconds=1))
    # готовые производные не раскрывают внутренние пути даже в компактном ответе
    media_id = await pool.fetchval(
        "INSERT INTO media(post_id,path,mime_type,size,processing_state,display_path,preview_path,"
        "public_key) VALUES($1,'quarantine/test','image/png',1,'ready','display/test.webp',"
        "'previews/test.webp',$2) RETURNING id", thread.post.id, "a"*48,
    )
    await pool.execute(
        "UPDATE media SET display_path=$2,preview_path=$3 WHERE id=$1", media_id,
        f"display/{media_id}.webp", f"previews/{media_id}.webp",
    )
    result = await PopularService(pool).get()
    assert result.items[0].preview.preview_url == "/media/"+ "a"*48 + "/preview"
    assert "quarantine" not in result.model_dump_json()
    delivery = MediaDeliveryService(MediaDeliveryRepository(pool))
    assert (await delivery.resolve("a"*48, "preview", None)).content_type == "image/webp"
    await pool.execute("UPDATE posts SET is_hidden=true WHERE id=$1", thread.post.id)
    assert not (await PopularService(pool).get()).items
    assert await delivery.resolve("a"*48, "preview", None) is None
    await pool.execute("UPDATE posts SET is_hidden=false WHERE id=$1", thread.post.id)
    await pool.execute("UPDATE media SET processing_state='failed'")
    assert (await PopularService(pool).get()).items[0].preview is None


@pytest.mark.anyio
async def test_popular_representative_plan(history_db, record_property):
    _, pool, run = history_db
    await run()
    identity = await board(pool)
    await pool.execute(
        "INSERT INTO threads(board_id,thread_number) SELECT $1,g FROM generate_series(1,500) g",
        identity,
    )
    await pool.execute(
        "INSERT INTO posts(thread_id,body,created_at) SELECT t.id,'plan',"
        "CASE WHEN g BETWEEN 1 AND 5 THEN now()-interval '1 hour' "
        "ELSE now()-interval '30 days' END "
        "FROM threads t CROSS JOIN generate_series(0,39) g ORDER BY g,t.id"
    )
    await pool.execute("ANALYZE posts")
    await pool.execute("ANALYZE threads")
    async with pool.acquire() as connection:
        raw = await connection.fetchval("EXPLAIN(ANALYZE,BUFFERS,FORMAT JSON) "+POPULAR_SQL,
                                        datetime.now(UTC), timedelta(hours=24), 6)
    plan = json.loads(raw)[0]
    record_property("popular_execution_ms", plan["Execution Time"])
    assert "posts_thread_listing_idx" in raw
    def nodes(node):
        return [(node["Node Type"], node.get("Index Name"), node.get("Actual Rows"))] + [
            item for child in node.get("Plans", []) for item in nodes(child)
        ]
    record_property("popular_plan_nodes", json.dumps(nodes(plan["Plan"])))
    assert plan["Plan"]["Actual Rows"] == 6
