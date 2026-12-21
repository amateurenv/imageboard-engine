"""рейтинг вычисляется sql без кеша содержимого, сортировки в python и N+1"""

from datetime import timedelta

from asyncpg import Connection

from app.core.site_settings import PopularSettings, StatisticsSettings

POPULAR_SQL = """
WITH ranked AS (
    SELECT t.id, t.thread_number, t.subject, b.slug AS board_slug, b.title AS board_title,
           op.id AS op_id, count(*)::bigint AS reply_count, max(p.created_at) AS latest
    FROM posts p
    JOIN threads t ON t.id=p.thread_id
    JOIN boards b ON b.id=t.board_id
    CROSS JOIN LATERAL (
        SELECT id,is_hidden FROM posts WHERE thread_id=t.id ORDER BY id LIMIT 1
    ) op
    WHERE b.is_active AND b.board_type='public' AND NOT t.is_hidden AND NOT t.is_archived
      AND NOT op.is_hidden AND NOT p.is_hidden AND p.id > op.id
      AND p.created_at >= $1::timestamptz-$2::interval AND p.created_at < $1
    GROUP BY t.id,b.id,op.id
    ORDER BY count(*) DESC,max(p.created_at) DESC,t.id DESC LIMIT $3
)
SELECT ranked.*,op.body FROM ranked JOIN posts op ON op.id=ranked.op_id
ORDER BY ranked.reply_count DESC, ranked.latest DESC, ranked.id DESC
"""


async def popular_configuration(
    connection: Connection,
) -> tuple[PopularSettings, StatisticsSettings]:
    rows = await connection.fetch(
        "SELECT key,value FROM site_settings WHERE key IN ('popular','statistics')"
    )
    values = {row["key"]: row["value"] for row in rows}
    return (
        PopularSettings.model_validate_json(values["popular"]) if "popular" in values
        else PopularSettings(),
        StatisticsSettings.model_validate_json(values["statistics"]) if "statistics" in values
        else StatisticsSettings(),
    )


async def ranked_threads(connection: Connection, as_of, hours: int, limit: int):
    return await connection.fetch(POPULAR_SQL, as_of, timedelta(hours=hours), limit)
