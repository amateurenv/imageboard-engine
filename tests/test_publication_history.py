import asyncio
import os
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import asyncpg
import pytest

from app.repositories.boards import BoardsRepository
from app.repositories.publication_history import prune_publication_facts
from app.repositories.threads import Publication, ThreadsRepository
from scripts import migrate


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def history_db(monkeypatch, request):
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is required")
    connect = asyncpg.connect
    connection = await connect(url)
    schema = "test_history_" + uuid4().hex
    await connection.execute(f'CREATE SCHEMA "{schema}"')
    await connection.execute(f'SET search_path TO "{schema}"')
    pool = None
    try:
        if getattr(request, "param", None) != "fresh":
            await connection.execute(
                "CREATE TABLE schema_migrations (migration_id text PRIMARY KEY, checksum text, "
                "applied_at timestamptz NOT NULL DEFAULT now())"
            )
            for path in migrate.get_migration_files():
                if path.name.startswith("031_"):
                    break
                async with connection.transaction():
                    await migrate.execute_migration(connection, path.stem, path.read_text())
                    await connection.execute(
                        "INSERT INTO schema_migrations (migration_id,checksum) VALUES ($1,$2)",
                        path.stem, migrate.get_checksum(path),
                    )

        async def scoped_connect(*args, **kwargs):
            kwargs["server_settings"] = {"search_path": schema}
            return await connect(*args, **kwargs)

        monkeypatch.setattr(migrate.asyncpg, "connect", scoped_connect)
        monkeypatch.setattr(migrate, "get_settings", lambda: SimpleNamespace(database_url=url))
        pool = await asyncpg.create_pool(
            url, min_size=1, max_size=12, server_settings={"search_path": schema},
        )
        yield connection, pool, migrate.run_migrations
    finally:
        if pool:
            await pool.close()
        await connection.execute(f'DROP SCHEMA "{schema}" CASCADE')
        await connection.close()


async def board(pool, slug="history"):
    return await pool.fetchval("INSERT INTO boards (slug,title) VALUES ($1,$1) RETURNING id", slug)


async def publish(pool, board_id, key=None):
    return await ThreadsRepository(pool).create_thread(
        board_id=board_id, subject="History", author_name=None, body="OP",
        publication=Publication(key_hash=key),
    )


async def totals(pool, board_id):
    row = await pool.fetchrow(
        "SELECT published_posts,created_threads FROM board_publication_history WHERE board_id=$1",
        board_id,
    )
    return tuple(row)


@pytest.mark.anyio
@pytest.mark.parametrize("history_db", ["fresh", "upgrade"], indirect=True)
async def test_history_install_and_rerun(history_db, request):
    _, pool, run = history_db
    await run()
    initial = dict(await pool.fetchrow("SELECT * FROM publication_history_state"))
    assert initial["prehistory_complete"] == (request.node.callspec.params["history_db"] == "fresh")
    await run()
    assert dict(await pool.fetchrow("SELECT * FROM publication_history_state")) == initial
    assert await pool.fetchval(
        "SELECT count(*) FROM schema_migrations"
    ) == len(migrate.get_migration_files())
    identity = await board(pool)
    await publish(pool, identity)
    assert await totals(pool, identity) == (1, 1)


@pytest.mark.anyio
async def test_history_backfill_and_migration_rollback(history_db):
    connection, pool, run = history_db
    identity = await board(pool)
    creation = await publish(pool, identity)
    await pool.execute(
        "INSERT INTO posts (thread_id,body,created_at,is_hidden) "
        "VALUES ($1,'old',now()-interval '200 hours',true)", creation.thread.id,
    )
    settings = list(await pool.fetch("SELECT key,value FROM site_settings ORDER BY key"))
    path = migrate.MIGRATIONS_DIR / "031_publication_history.sql"
    with pytest.raises(RuntimeError):
        async with connection.transaction():
            await connection.execute(path.read_text())
            raise RuntimeError("rollback migration")
    assert await connection.fetchval("SELECT to_regclass('board_publication_history')") is None
    await run()
    state = await pool.fetchrow("SELECT * FROM publication_history_state")
    assert not state["prehistory_complete"]
    assert (state["initial_posts"], state["initial_threads"]) == (2, 1)
    assert await totals(pool, identity) == (2, 1)
    assert await pool.fetchval("SELECT count(*) FROM publication_history_facts") == 1
    assert list(await pool.fetch("SELECT key,value FROM site_settings ORDER BY key")) == settings
    await publish(pool, identity)
    assert await totals(pool, identity) == (3, 2)


@pytest.mark.anyio
async def test_history_visibility_deletion_and_reused_slug(history_db):
    _, pool, run = history_db
    await run()
    identity = await board(pool)
    creation = await publish(pool, identity)
    repository = ThreadsRepository(pool)
    reply = await repository.create_post(
        thread_id=creation.thread.id, author_name=None, body="Reply", reference_ids=[],
    )
    for hidden in (True, False):
        await pool.execute("UPDATE posts SET is_hidden=$1", hidden)
        await pool.execute("UPDATE threads SET is_hidden=$1,is_archived=$1", hidden)
        assert await totals(pool, identity) == (2, 1)
        current = await BoardsRepository(pool).get_active_board("history", 24)
        assert (current.thread_count, current.post_count, current.active_post_count) == (
            0 if hidden else 1, 2, 2,
        )
    await repository.delete_post(reply.post.id)
    assert await totals(pool, identity) == (2, 1)
    await repository.delete_thread(creation.thread.id)
    assert await totals(pool, identity) == (2, 1)
    await publish(pool, identity)
    await BoardsRepository(pool).delete_board_with_threads("history")
    assert await totals(pool, identity) == (3, 2)
    new = await board(pool)
    assert new != identity
    await publish(pool, new)
    assert await totals(pool, new) == (1, 1)
    assert await totals(pool, identity) == (3, 2)


@pytest.mark.anyio
async def test_history_idempotency_concurrency_and_rollback(history_db):
    _, pool, run = history_db
    await run()
    identity = await board(pool)
    outcomes = await asyncio.gather(
        *(publish(pool, identity, "same-key") for _ in range(5)), return_exceptions=True,
    )
    assert sum(not isinstance(result, Exception) for result in outcomes) == 1
    assert all(not isinstance(result, Exception) or isinstance(result, asyncpg.UniqueViolationError)
               for result in outcomes)
    await asyncio.gather(*(publish(pool, identity, f"key-{i}") for i in range(12)))
    assert await totals(pool, identity) == (13, 13)
    with pytest.raises(asyncpg.UniqueViolationError):
        await publish(pool, identity, "same-key")
    with pytest.raises(RuntimeError):
        async with pool.acquire() as connection, connection.transaction():
            await connection.execute(
                "INSERT INTO posts (thread_id,body) SELECT id,'rollback' FROM threads LIMIT 1"
            )
            raise RuntimeError("rollback post")
    assert await totals(pool, identity) == (13, 13)
    assert await pool.fetchval("SELECT count(*) FROM publication_history_facts") == 13
    threads = await pool.fetch("SELECT id FROM threads")
    await asyncio.gather(*(ThreadsRepository(pool).create_post(
        thread_id=row["id"], author_name=None, body="parallel reply", reference_ids=[],
        publication=Publication(key_hash=f"reply-{row['id']}"),
    ) for row in threads))
    assert await totals(pool, identity) == (26, 13)
    owner = await pool.fetchval(
        "INSERT INTO users (login,password_hash,role) "
        "VALUES ('profile','unused','user') RETURNING id"
    )
    personal = await pool.fetchval(
        "INSERT INTO boards (slug,title,board_type,owner_user_id) "
        "VALUES ('personal','Personal','profile',$1) RETURNING id", owner,
    )
    await publish(pool, personal)
    assert await totals(pool, personal) == (1, 1)


@pytest.mark.anyio
async def test_history_window_cleanup_and_late_commit(history_db):
    _, pool, run = history_db
    await run()
    identity = await board(pool)
    creation = await publish(pool, identity)
    cutoff = datetime.now(UTC) - timedelta(hours=169)
    stamps = [cutoff-timedelta(microseconds=1), cutoff, cutoff+timedelta(microseconds=1)]
    for stamp in stamps:
        await pool.execute(
            "INSERT INTO posts (thread_id,created_at) VALUES ($1,$2)", creation.thread.id, stamp,
        )
    before = await totals(pool, identity)
    assert await prune_publication_facts(pool, before=cutoff, limit=1) == 1
    assert await pool.fetchval(
        "SELECT count(*) FROM publication_history_facts WHERE created_at=$1", cutoff
    ) == 1
    as_of = cutoff + timedelta(hours=168)
    assert await pool.fetchval(
        "SELECT count(*) FROM publication_history_facts WHERE created_at >= $1 "
        "AND created_at < $2", cutoff, as_of,
    ) == 2
    async with pool.acquire() as connection:
        transaction = connection.transaction()
        await transaction.start()
        await connection.execute(
            "INSERT INTO posts (thread_id,created_at) VALUES ($1,$2)",
            creation.thread.id, cutoff-timedelta(seconds=1),
        )
        await prune_publication_facts(pool, before=cutoff)
        await transaction.commit()
    assert await prune_publication_facts(pool, before=cutoff) == 1
    assert await totals(pool, identity) == (before[0]+1, before[1])
    with pytest.raises(ValueError):
        await prune_publication_facts(pool, before=datetime.now(UTC))


@pytest.mark.anyio
async def test_history_parallel_create_delete(history_db):
    _, pool, run = history_db
    await run()
    identity = await board(pool)
    repository = ThreadsRepository(pool)
    creations = await asyncio.gather(*(publish(pool, identity) for _ in range(10)))
    await asyncio.wait_for(asyncio.gather(
        *(repository.delete_thread(item.thread.id) for item in creations),
        *(publish(pool, identity) for _ in range(10)),
    ), timeout=15)
    assert await totals(pool, identity) == (20, 20)
    replies = 0
    for _ in range(10):
        created = await publish(pool, identity)
        reply, _deleted = await asyncio.wait_for(asyncio.gather(
            repository.create_post(thread_id=created.thread.id, author_name=None,
                                   body="race", reference_ids=[]),
            repository.delete_thread(created.thread.id),
        ), timeout=15)
        replies += reply is not None
    assert await totals(pool, identity) == (30+replies, 30)


@pytest.mark.anyio
async def test_history_migration_waits_for_existing_writer(history_db):
    _, pool, run = history_db
    identity = await board(pool)
    async with pool.acquire() as connection:
        transaction = connection.transaction()
        await transaction.start()
        thread = await connection.fetchval(
            "INSERT INTO threads (board_id,thread_number) VALUES ($1,1) RETURNING id", identity
        )
        await connection.execute("INSERT INTO posts (thread_id) VALUES ($1)", thread)
        await connection.execute("UPDATE boards SET next_thread_number=2 WHERE id=$1", identity)
        migration = asyncio.create_task(run())
        await asyncio.sleep(0.1)
        assert not migration.done()
        await transaction.commit()
        await asyncio.wait_for(migration, timeout=15)
    assert await totals(pool, identity) == (1, 1)
    await publish(pool, identity)
    assert await totals(pool, identity) == (2, 2)
