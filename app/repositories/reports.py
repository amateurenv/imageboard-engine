"""хранение жалоб и проверка доступности целей"""

from datetime import datetime
from uuid import UUID

from asyncpg import Connection, Record


async def create_report(
    connection: Connection,
    target_type: str,
    target_id: int | None,
    reason: str,
    comment: str | None,
    user_id: int | None,
    guest_hash: str | None,
    board_slug: str | None = None,
    banner_version: UUID | None = None,
) -> bool:
    if target_type == "banner":
        target = await connection.fetchrow(
            """SELECT id AS board_id, NULL::bigint AS thread_id FROM boards
               WHERE slug=$1 AND board_type='profile' AND is_active AND banner_version=$2
               FOR SHARE""",
            board_slug,
            banner_version,
        )
        if target is not None:
            target_id = target["board_id"]
    elif target_type == "thread":
        target = await connection.fetchrow(
            """SELECT t.id AS thread_id, b.id AS board_id FROM threads t
               JOIN boards b ON b.id=t.board_id
               WHERE t.id=$1 AND NOT t.is_hidden AND b.is_active
               FOR SHARE OF t, b""",
            target_id,
        )
    else:
        target = await connection.fetchrow(
            """SELECT t.id AS thread_id, b.id AS board_id,
                      p.id=(SELECT min(id) FROM posts WHERE thread_id=t.id) AS is_op
               FROM posts p JOIN threads t ON t.id=p.thread_id
               JOIN boards b ON b.id=t.board_id
               WHERE p.id=$1 AND NOT p.is_hidden AND NOT t.is_hidden AND b.is_active
               FOR SHARE OF p, t, b""",
            target_id,
        )
    if target is None:
        return False
    if target_type == "post" and target["is_op"]:
        target_type, target_id = "thread", target["thread_id"]
    await connection.execute(
        """INSERT INTO reports
           (target_type,target_id,board_id,thread_id,reason,comment,reporter_user_id,guest_token_hash,banner_version)
           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9) ON CONFLICT DO NOTHING""",
        target_type,
        target_id,
        target["board_id"],
        target["thread_id"],
        reason,
        comment,
        user_id,
        guest_hash,
        banner_version,
    )
    return True


async def cleanup_reports(connection: Connection, limit: int) -> tuple[int, int]:
    expired = await connection.fetch(
        """WITH selected AS (
               SELECT id FROM reports WHERE status='open'
               AND created_at <= now() - interval '180 days'
               ORDER BY created_at,id LIMIT $1 FOR UPDATE SKIP LOCKED
           ), updated AS (
               UPDATE reports SET status='closed', resolution='expired', resolved_at=now()
               WHERE id IN (SELECT id FROM selected) RETURNING id
           )
           INSERT INTO moderation_log (action,target_type,target_id,metadata)
           SELECT 'report_expired','report',id,'{"resolution":"expired"}'::jsonb FROM updated
           RETURNING id""",
        limit,
    )
    deleted = await connection.fetch(
        """WITH selected AS (
               SELECT id FROM reports WHERE resolved_at <= now() - interval '90 days'
               ORDER BY resolved_at,id LIMIT $1 FOR UPDATE SKIP LOCKED
           ) DELETE FROM reports WHERE id IN (SELECT id FROM selected) RETURNING id""",
        limit,
    )
    return len(expired), len(deleted)


async def list_reports(
    connection: Connection,
    status: str,
    board_id: int | None,
    target_type: str | None,
    reason: str | None,
    after_time: datetime | None,
    after_id: int | None,
    limit: int,
) -> list[Record]:
    return await connection.fetch(
        """SELECT r.id,r.target_type,r.target_id,r.board_id,r.thread_id,r.reason,r.comment,
                  r.status,r.resolution,r.created_at,r.resolved_at,
                  b.slug AS board_slug,b.is_active AS board_active,
                  b.banner_version AS current_banner_version,
                  r.banner_version AS reported_banner_version,
                  t.id AS existing_thread,t.subject,t.is_hidden AS thread_hidden,t.is_locked,
                  p.id AS existing_post,p.body,p.author_name,p.public_author_handle,
                  p.is_hidden AS post_hidden,
                  ARRAY(SELECT m.public_key FROM media m WHERE m.post_id=p.id
                        AND m.processing_state='ready' AND m.public_key IS NOT NULL
                        ORDER BY m.attachment_position, m.id) AS media_keys
           FROM reports r
           LEFT JOIN boards b ON b.id=r.board_id
           LEFT JOIN threads t ON t.id=r.thread_id AND t.board_id=r.board_id
                               AND r.target_type <> 'banner'
           LEFT JOIN posts p ON p.id=CASE WHEN r.target_type='post' THEN r.target_id
                 ELSE (SELECT min(id) FROM posts WHERE thread_id=t.id) END
                 AND p.thread_id=t.id
           WHERE r.status=$1 AND ($2::bigint IS NULL OR r.board_id=$2)
             AND ($3::text IS NULL OR r.target_type=$3)
             AND ($4::text IS NULL OR r.reason=$4)
             AND ($5::timestamptz IS NULL OR (r.created_at,r.id)>($5,$6))
           ORDER BY r.created_at,r.id LIMIT $7""",
        status,
        board_id,
        target_type,
        reason,
        after_time,
        after_id,
        limit,
    )


async def lock_report(connection: Connection, report_id: int) -> Record | None:
    return await connection.fetchrow("SELECT * FROM reports WHERE id=$1 FOR UPDATE", report_id)


async def lock_target(connection: Connection, report: Record) -> dict[str, bool | None]:
    if report["target_type"] == "banner":
        board = await connection.fetchrow(
            "SELECT id,is_active,banner_version FROM boards WHERE id=$1 FOR UPDATE NOWAIT",
            report["board_id"],
        )
        current = board["banner_version"] if board is not None else None
        return {
            "exists": current == report["banner_version"] and current is not None,
            "hidden": None,
            "thread_hidden": None,
            "locked": None,
            "board_active": board["is_active"] if board else None,
            "banner_version": current,
        }
    post = None
    if report["target_type"] == "post":
        post = await connection.fetchrow(
            "SELECT id,is_hidden FROM posts WHERE id=$1 AND thread_id=$2 FOR UPDATE",
            report["target_id"],
            report["thread_id"],
        )
    thread = await connection.fetchrow(
        "SELECT id,board_id,is_hidden,is_locked FROM threads WHERE id=$1 FOR UPDATE NOWAIT",
        report["thread_id"],
    )
    board = None
    if thread is not None:
        board = await connection.fetchrow(
            "SELECT is_active FROM boards WHERE id=$1 FOR SHARE NOWAIT", report["board_id"]
        )
    exists = thread is not None and (report["target_type"] == "thread" or post is not None)
    if not exists or board is None:
        return {
            "exists": False,
            "hidden": None,
            "thread_hidden": None,
            "locked": None,
            "board_active": None,
        }
    return {
        "exists": True,
        "hidden": thread["is_hidden"] if post is None else post["is_hidden"],
        "thread_hidden": thread["is_hidden"],
        "locked": thread["is_locked"],
        "board_active": board["is_active"],
    }


async def update_target(connection: Connection, report: Record, action: str) -> None:
    if action in {"hide", "restore"}:
        if report["target_type"] == "thread":
            await connection.execute(
                "UPDATE threads SET is_hidden=$2 WHERE id=$1", report["target_id"], action == "hide"
            )
        else:
            await connection.execute(
                "UPDATE posts SET is_hidden=$2 WHERE id=$1", report["target_id"], action == "hide"
            )
    elif action == "lock":
        await connection.execute(
            "UPDATE threads SET is_locked=true WHERE id=$1", report["thread_id"]
        )


async def resolve_report(connection: Connection, report_id: int, action: str) -> None:
    status = "dismissed" if action == "dismiss" else "closed"
    await connection.execute(
        "UPDATE reports SET status=$2,resolution=$3,resolved_at=now() WHERE id=$1",
        report_id,
        status,
        action,
    )
