"""избранное, подписки и личные уведомления в postgresql"""

from asyncpg import Connection, Record

# строковые элементы выбираются только из закрытого набора
TABLES = {
    "boards": ("favorite_boards", "board_id", 100),
    "threads": ("favorite_threads", "thread_id", 500),
    "subscriptions": ("thread_subscriptions", "thread_id", 500),
}

VISIBLE_REASON = """
EXISTS (
 SELECT 1 FROM notification_reasons r
 LEFT JOIN posts target ON target.id=r.target_post_id
 LEFT JOIN threads target_thread ON target_thread.id=target.thread_id
 LEFT JOIN boards target_board ON target_board.id=target_thread.board_id
 WHERE r.notification_id=n.id AND (r.kind='subscription' OR
   (NOT target.is_hidden AND NOT target_thread.is_hidden AND target_board.is_active
    AND target.author_user_id=n.user_id))
)
"""
VISIBLE_NOTIFICATION = f"""
p.is_hidden=false AND t.is_hidden=false AND b.is_active
AND n.created_at >= now() - interval '90 days' AND {VISIBLE_REASON}
"""


async def cleanup_expired_notifications(connection: Connection, limit: int) -> int:
    """удалить ограниченную пачку истёкших записей"""

    return await connection.fetchval(
        """
      WITH expired AS (
        SELECT id FROM notifications WHERE created_at < now() - interval '90 days'
        ORDER BY created_at,id LIMIT $1 FOR UPDATE SKIP LOCKED
      ), removed AS (
        DELETE FROM notifications WHERE id IN (SELECT id FROM expired) RETURNING id
      ) SELECT count(*) FROM removed
    """,
        limit,
    )


class AccountFeaturesRepository:
    def __init__(self, connection: Connection) -> None:
        self.connection = connection

    async def lock_user(self, user_id: int) -> None:
        await self.connection.fetchval(
            "SELECT id FROM users WHERE id=$1 FOR NO KEY UPDATE", user_id
        )

    async def resolve_board(self, kind: str, slug: str) -> int | None:
        return await self.connection.fetchval(
            "SELECT id FROM boards WHERE is_active AND board_type=$1 AND slug=$2", kind, slug
        )

    async def find_board(self, kind: str, slug: str) -> int | None:
        return await self.connection.fetchval(
            "SELECT id FROM boards WHERE board_type=$1 AND slug=$2", kind, slug
        )

    async def subscription_capacity(self, user_id: int, thread_id: int) -> tuple[bool, int]:
        row = await self.connection.fetchrow(
            """
          SELECT count(*) AS total, count(*) FILTER (WHERE user_id=$1) > 0 AS present
          FROM thread_subscriptions WHERE thread_id=$2
        """,
            user_id,
            thread_id,
        )
        assert row is not None
        return bool(row["present"]), int(row["total"])

    async def resolve_thread(self, thread_id: int, *, lock: bool = False) -> int | None:
        suffix = " FOR UPDATE OF t" if lock else ""
        return await self.connection.fetchval(
            "SELECT t.id FROM threads t JOIN boards b ON b.id=t.board_id "
            "WHERE t.id=$1 AND NOT t.is_hidden AND b.is_active" + suffix,
            thread_id,
        )

    async def put(self, user_id: int, kind: str, resource_id: int) -> bool:
        table, column, maximum = TABLES[kind]
        if await self.connection.fetchval(
            f"SELECT EXISTS(SELECT 1 FROM {table} WHERE user_id=$1 AND {column}=$2)",
            user_id,
            resource_id,
        ):
            return True
        count = await self.connection.fetchval(
            f"SELECT count(*) FROM {table} WHERE user_id=$1", user_id
        )
        if count >= maximum:
            return False
        await self.connection.execute(
            f"INSERT INTO {table}(user_id,{column}) VALUES($1,$2) ON CONFLICT DO NOTHING",
            user_id,
            resource_id,
        )
        return True

    async def delete(self, user_id: int, kind: str, resource_id: int) -> None:
        table, column, _ = TABLES[kind]
        await self.connection.execute(
            f"DELETE FROM {table} WHERE user_id=$1 AND {column}=$2", user_id, resource_id
        )

    async def list_resources(
        self, user_id: int, kind: str, before: int | None, limit: int
    ) -> list[Record]:
        table, column, _ = TABLES[kind]
        if kind == "boards":
            sql = f"""SELECT b.id,b.slug,b.title,b.board_type,b.is_nsfw
                FROM {table} f JOIN boards b ON b.id=f.{column}
                WHERE f.user_id=$1 AND ($2::bigint IS NULL OR f.{column}<$2) AND b.is_active
                ORDER BY f.{column} DESC LIMIT $3"""
        else:
            sql = f"""SELECT t.id,t.thread_number,t.is_archived,b.slug,b.board_type
                FROM {table} f JOIN threads t ON t.id=f.{column}
                JOIN boards b ON b.id=t.board_id
                WHERE f.user_id=$1 AND ($2::bigint IS NULL OR f.{column}<$2)
                  AND NOT t.is_hidden AND b.is_active
                ORDER BY f.{column} DESC LIMIT $3"""
        return await self.connection.fetch(sql, user_id, before, limit)

    async def list_notifications(
        self, user_id: int, before: int | None, limit: int
    ) -> list[Record]:
        return await self.connection.fetch(
            f"""
          SELECT n.id,n.post_id,n.created_at,n.read_at,t.thread_number,t.is_archived,
                 b.slug,b.board_type,
                 ARRAY(SELECT DISTINCT r.kind FROM notification_reasons r
                   LEFT JOIN posts target ON target.id=r.target_post_id
                   LEFT JOIN threads tt ON tt.id=target.thread_id
                   LEFT JOIN boards tb ON tb.id=tt.board_id
                   WHERE r.notification_id=n.id AND (r.kind='subscription' OR
                     (NOT target.is_hidden AND NOT tt.is_hidden AND tb.is_active
                      AND target.author_user_id=n.user_id)) ORDER BY r.kind) AS reasons
          FROM notifications n JOIN posts p ON p.id=n.post_id
          JOIN threads t ON t.id=p.thread_id JOIN boards b ON b.id=t.board_id
          WHERE n.user_id=$1 AND ($2::bigint IS NULL OR n.id<$2) AND {VISIBLE_NOTIFICATION}
          ORDER BY n.id DESC LIMIT $3
        """,
            user_id,
            before,
            limit,
        )

    async def unread_count(self, user_id: int) -> int:
        return await self.connection.fetchval(
            f"""
          SELECT count(*) FROM notifications n JOIN posts p ON p.id=n.post_id
          JOIN threads t ON t.id=p.thread_id JOIN boards b ON b.id=t.board_id
          WHERE n.user_id=$1 AND n.read_at IS NULL AND {VISIBLE_NOTIFICATION}
        """,
            user_id,
        )

    async def notification_visible(self, user_id: int, notification_id: int) -> bool:
        return await self.connection.fetchval(
            f"""
          SELECT EXISTS(SELECT 1 FROM notifications n JOIN posts p ON p.id=n.post_id
          JOIN threads t ON t.id=p.thread_id JOIN boards b ON b.id=t.board_id
          WHERE n.user_id=$1 AND n.id=$2 AND {VISIBLE_NOTIFICATION})
        """,
            user_id,
            notification_id,
        )

    async def mark_read(self, user_id: int, notification_id: int | None) -> int:
        result = await self.connection.execute(
            f"""
          UPDATE notifications n SET read_at=clock_timestamp()
          FROM posts p JOIN threads t ON t.id=p.thread_id JOIN boards b ON b.id=t.board_id
          WHERE n.post_id=p.id AND n.user_id=$1 AND n.read_at IS NULL
          AND ($2::bigint IS NULL OR n.id=$2) AND {VISIBLE_NOTIFICATION}
        """,
            user_id,
            notification_id,
        )
        return int(result.split()[-1])


async def create_notifications(
    connection: Connection, post_id: int, thread_id: int, actor_id: int | None
) -> None:
    """записать получателей и причины в транзакции новой публикации"""
    reasons = await connection.fetch(
        """
      SELECT s.user_id,'subscription'::text AS kind,NULL::bigint AS target_id
      FROM thread_subscriptions s WHERE s.thread_id=$1
      UNION
      SELECT op.author_user_id,'op_reply',op.id FROM (
        SELECT id,author_user_id,is_hidden FROM posts WHERE thread_id=$1 ORDER BY id LIMIT 1
      ) op WHERE NOT op.is_hidden AND op.author_user_id IS NOT NULL
      UNION
      SELECT target.author_user_id,'reference',target.id
      FROM post_references r JOIN posts target ON target.id=r.target_post_id
      JOIN threads t ON t.id=target.thread_id JOIN boards b ON b.id=t.board_id
      WHERE r.source_post_id=$2 AND target.author_user_id IS NOT NULL
        AND NOT target.is_hidden AND NOT t.is_hidden AND b.is_active
    """,
        thread_id,
        post_id,
    )
    selected = [
        (r["user_id"], r["kind"], r["target_id"]) for r in reasons if r["user_id"] != actor_id
    ]
    if not selected:
        return
    user_ids = sorted({item[0] for item in selected})
    # единый порядок блокировок предотвращает взаимную блокировку получателей
    await connection.fetch(
        "SELECT id FROM users WHERE id=ANY($1::bigint[]) ORDER BY id FOR NO KEY UPDATE", user_ids
    )
    await connection.execute(
        """
      INSERT INTO notifications(user_id,post_id)
      SELECT user_id,$2 FROM unnest($1::bigint[]) AS user_id ON CONFLICT DO NOTHING
    """,
        user_ids,
        post_id,
    )
    await connection.execute(
        """
      INSERT INTO notification_reasons(notification_id,kind,target_post_id)
      SELECT n.id,items.kind,items.target_id
      FROM unnest($1::bigint[],$2::text[],$3::bigint[]) AS items(user_id,kind,target_id)
      JOIN notifications n ON n.user_id=items.user_id AND n.post_id=$4
      ON CONFLICT DO NOTHING
    """,
        [x[0] for x in selected],
        [x[1] for x in selected],
        [x[2] for x in selected],
        post_id,
    )
    await connection.execute(
        """
      DELETE FROM notifications n USING (
        SELECT excess.id
        FROM unnest($1::bigint[]) AS recipient(user_id)
        CROSS JOIN LATERAL (
          SELECT id FROM notifications
          WHERE user_id=recipient.user_id ORDER BY id DESC OFFSET 1000
        ) excess
        UNION ALL
        SELECT id FROM notifications
        WHERE created_at < now() - interval '90 days' AND user_id=ANY($1::bigint[])
      ) doomed WHERE n.id=doomed.id
    """,
        user_ids,
    )
