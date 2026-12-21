"""пакетная очистка только после согласования границы удержания снимков"""

from datetime import datetime

from asyncpg import Pool


async def prune_publication_facts(pool: Pool, *, before: datetime, limit: int = 1000) -> int:
    if before.tzinfo is None or not 1 <= limit <= 10000:
        raise ValueError("invalid history cleanup boundary or batch size")
    async with pool.acquire() as connection, connection.transaction():
        # одна строка блокируется только обслуживанием, публикации её не обновляют
        state = await connection.fetchrow(
            "SELECT journal_retained_from FROM publication_history_state FOR UPDATE"
        )
        safe = await connection.fetchval(
            "SELECT $1::timestamptz <= clock_timestamp() - interval '168 hours 10 minutes'", before
        )
        if not safe or state is None:
            raise ValueError("history cleanup boundary is too recent")
        rows = await connection.fetch(
            """WITH batch AS (
                SELECT post_id FROM publication_history_facts WHERE created_at < $1
                ORDER BY created_at, post_id LIMIT $2 FOR UPDATE SKIP LOCKED
            )
            DELETE FROM publication_history_facts WHERE post_id IN (SELECT post_id FROM batch)
            RETURNING post_id""", before, limit,
        )
        if rows:
            # даже частично удалённый интервал уже нельзя обещать как полный
            await connection.execute(
                "UPDATE publication_history_state SET journal_retained_from="
                "GREATEST(journal_retained_from, $1)", before,
            )
        return len(rows)
