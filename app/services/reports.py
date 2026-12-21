"""правила подачи жалоб"""

import asyncio
from pathlib import Path

from asyncpg import DeadlockDetectedError, LockNotAvailableError, Pool, PostgresError
from fastapi import HTTPException
from pydantic import ValidationError
from redis.exceptions import RedisError

from app.core.pagination import _decode, _encode
from app.repositories.reports import (
    create_report,
    list_reports,
    lock_report,
    lock_target,
    resolve_report,
    update_target,
)
from app.repositories.threads import ThreadsRepository
from app.repositories.users import UserRecord, UsersRepository
from app.schemas.reports import ReportCreate, ReportCursor, ReportDecision
from app.services.branding import (
    BRANDING_LOCK,
    BrandingFiles,
    authorize_banner,
    cleanup_banner_files,
)
from app.services.spam import SpamService


async def submit_report(
    pool: Pool,
    spam: SpamService,
    report: ReportCreate,
    ip: str,
    user_id: int | None,
    guest_hash: str | None,
) -> None:
    identity = f"user:{user_id}" if user_id is not None else f"guest:{guest_hash}"
    try:
        async with asyncio.timeout(2):
            await spam.check_report_limit(ip, identity, user_id is not None)
    except RedisError, TimeoutError:
        raise HTTPException(503, detail="report_limit_unavailable") from None
    async with pool.acquire() as connection, connection.transaction():
        if not await create_report(
            connection,
            report.target_type,
            report.target_id,
            report.reason,
            report.comment,
            user_id,
            guest_hash,
            report.board_slug,
            report.banner_version,
        ):
            raise HTTPException(404, detail="target_not_found")


async def page_reports(
    pool: Pool,
    status: str,
    board_id: int | None,
    target_type: str | None,
    reason: str | None,
    cursor: str | None,
    limit: int,
) -> dict[str, object]:
    filters = {"status": status, "board_id": board_id, "target_type": target_type, "reason": reason}
    position = None
    if cursor:
        try:
            position = ReportCursor.model_validate(_decode(cursor))
            if any(getattr(position, key) != value for key, value in filters.items()):
                raise ValueError("cursor filters changed")
        except ValidationError, ValueError, TypeError, OverflowError:
            raise HTTPException(422, detail="invalid_cursor") from None
    async with pool.acquire() as connection:
        rows = await list_reports(
            connection,
            status,
            board_id,
            target_type,
            reason,
            position.created_at if position else None,
            position.id if position else None,
            limit + 1,
        )
    items = []
    for row in rows[:limit]:
        if row["target_type"] == "banner":
            current = row["current_banner_version"]
            exists = current is not None and current == row["reported_banner_version"]
            state = {
                "exists": exists,
                "hidden": None,
                "thread_hidden": None,
                "locked": None,
                "board_active": row["board_active"],
                "banner_version": str(current) if current else None,
            }
            content = (
                {"banner_url": f"/api/v1/board-banners/{row['board_slug']}/{current.hex}.jpg"}
                if current and row["board_active"]
                else None
            )
            items.append(
                {
                    "id": row["id"],
                    "target_type": "banner",
                    "target_id": row["target_id"],
                    "board_id": row["board_id"],
                    "board_slug": row["board_slug"],
                    "thread_id": None,
                    "reason": row["reason"],
                    "comment": row["comment"],
                    "status": row["status"],
                    "resolution": row["resolution"],
                    "created_at": row["created_at"],
                    "resolved_at": row["resolved_at"],
                    "target_state": state,
                    "content": content,
                    "reported_banner_version": str(row["reported_banner_version"]),
                }
            )
            continue
        exists = (
            row["existing_thread"] is not None
            and (row["target_type"] == "thread" or row["existing_post"] is not None)
            and row["board_slug"] is not None
        )
        state = {
            "exists": exists,
            "hidden": (
                row["thread_hidden"] if row["target_type"] == "thread" else row["post_hidden"]
            )
            if exists
            else None,
            "thread_hidden": row["thread_hidden"] if exists else None,
            "locked": row["is_locked"] if exists else None,
            "board_active": row["board_active"] if exists else None,
        }
        content = None
        if exists:
            content = {
                "subject": row["subject"],
                "body": row["body"],
                "author_name": row["author_name"],
                "author_handle": row["public_author_handle"],
                "media_keys": row["media_keys"],
            }
        items.append(
            {
                "id": row["id"],
                "target_type": row["target_type"],
                "target_id": row["target_id"],
                "board_id": row["board_id"],
                "board_slug": row["board_slug"],
                "thread_id": row["thread_id"],
                "reason": row["reason"],
                "comment": row["comment"],
                "status": row["status"],
                "resolution": row["resolution"],
                "created_at": row["created_at"],
                "resolved_at": row["resolved_at"],
                "target_state": state,
                "content": content,
            }
        )
    next_cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]
        next_cursor = _encode(
            ReportCursor.model_validate(
                {
                    **filters,
                    "created_at": last["created_at"],
                    "id": last["id"],
                }
            )
        )
    return {"items": items, "next_cursor": next_cursor}


async def decide_report(
    pool: Pool, actor: UserRecord, report_id: int, decision: ReportDecision, media_root: Path | None
) -> None:
    threads = ThreadsRepository(pool)
    users = UsersRepository(pool)
    cleanup = False
    try:
        async with pool.acquire() as connection, connection.transaction():
            kind = await connection.fetchval(
                "SELECT target_type FROM reports WHERE id=$1", report_id
            )
            if kind == "banner":
                await connection.execute("SELECT pg_advisory_xact_lock($1)", BRANDING_LOCK)
            report = await lock_report(connection, report_id)
            if report is None:
                raise HTTPException(404, detail="report_not_found")
            if report["status"] != "open":
                raise HTTPException(409, detail="report_already_resolved")
            state = await lock_target(connection, report)
            expected = decision.expected.model_dump()
            if kind != "banner":
                expected.pop("banner_version")
            if state != expected:
                raise HTTPException(409, detail="target_changed")
            if kind == "banner" and decision.action not in {"dismiss", "close", "delete"}:
                raise HTTPException(409, detail="action_forbidden")
            if decision.action not in {"dismiss", "close"}:
                if not state["exists"]:
                    raise HTTPException(409, detail="target_unavailable")
                if decision.action == "hide" and state["hidden"]:
                    raise HTTPException(409, detail="target_changed")
                if decision.action == "restore" and not state["hidden"]:
                    raise HTTPException(409, detail="target_changed")
                if decision.action == "lock" and state["locked"]:
                    raise HTTPException(409, detail="target_changed")
                if decision.action == "delete":
                    if kind == "banner":
                        if media_root is None:
                            raise HTTPException(503, detail="branding_storage_unavailable")
                        if not state["board_active"]:
                            raise HTTPException(409, detail="target_unavailable")
                        board = await connection.fetchrow(
                            "SELECT id,board_type,owner_user_id FROM boards WHERE id=$1",
                            report["board_id"],
                        )
                        authorize_banner(board, actor, deleting=True, reason=decision.reason)
                        await connection.execute(
                            "UPDATE boards SET banner_version=NULL WHERE id=$1", report["board_id"]
                        )
                        await users.log_moderation_in_transaction(
                            connection,
                            actor.id,
                            "delete_board_banner",
                            "board",
                            report["board_id"],
                            reason=decision.reason,
                        )
                        cleanup = True
                        deleted = True
                    elif report["target_type"] == "thread":
                        deleted = await threads.delete_thread_in_transaction(
                            connection, report["target_id"]
                        )
                    else:
                        deleted = await threads.delete_non_opening_post_in_transaction(
                            connection, report["target_id"]
                        )
                    if not deleted:
                        raise HTTPException(409, detail="target_changed")
                else:
                    await update_target(connection, report, decision.action)
            await resolve_report(connection, report_id, decision.action)
            await users.log_moderation_in_transaction(
                connection,
                actor.id,
                "report_decision",
                "report",
                report_id,
                reason=decision.reason,
                metadata={
                    "action": decision.action,
                    "target_type": report["target_type"],
                    "target_id": report["target_id"],
                    "board_id": report["board_id"],
                    **(
                        {"banner_version": str(report["banner_version"])}
                        if kind == "banner"
                        else {}
                    ),
                },
            )
        if cleanup and media_root is not None:
            try:
                await cleanup_banner_files(pool, BrandingFiles(media_root))
            except OSError, PostgresError:
                pass
    except DeadlockDetectedError, LockNotAvailableError:
        raise HTTPException(409, detail="target_changed") from None
