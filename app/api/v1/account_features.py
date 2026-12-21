"""личные маршруты избранного, подписок и уведомлений"""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path, Query, Response

from app.api.dependencies import (
    CurrentUserDependency,
    PostgresPoolDependency,
    RedisClientDependency,
    require_csrf,
)
from app.schemas.account_features import (
    AccountPage,
    FavoriteBoardRead,
    FavoritesImport,
    FavoriteThreadRead,
    NotificationRead,
    UnreadCount,
)
from app.services.account_features import AccountFeaturesService

router = APIRouter(prefix="/me", tags=["favorites", "notifications"])
Id = Annotated[int, Path(ge=1, le=2**63 - 1)]
Slug = Annotated[str, Path(pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$")]
Limit = Annotated[int, Query(ge=1, le=50)]
Cursor = Annotated[str | None, Query(max_length=1024)]


@router.get(
    "/favorites", response_model=AccountPage[FavoriteBoardRead] | AccountPage[FavoriteThreadRead]
)
async def favorites(
    user: CurrentUserDependency,
    pool: PostgresPoolDependency,
    redis: RedisClientDependency,
    type: Literal["boards", "threads"],
    limit: Limit = 20,
    cursor: Cursor = None,
) -> dict[str, Any]:
    return await AccountFeaturesService(pool, redis).page(user.id, type, cursor, limit)


@router.put(
    "/favorites/boards/{board_type}/{slug}", status_code=204, dependencies=[Depends(require_csrf)]
)
async def put_board(
    user: CurrentUserDependency,
    pool: PostgresPoolDependency,
    redis: RedisClientDependency,
    board_type: Literal["public", "profile"],
    slug: Slug,
) -> Response:
    await AccountFeaturesService(pool, redis).put_board(user.id, board_type, slug)
    return Response(status_code=204)


@router.delete(
    "/favorites/boards/{board_type}/{slug}", status_code=204, dependencies=[Depends(require_csrf)]
)
async def delete_board(
    user: CurrentUserDependency,
    pool: PostgresPoolDependency,
    redis: RedisClientDependency,
    board_type: Literal["public", "profile"],
    slug: Slug,
) -> Response:
    await AccountFeaturesService(pool, redis).delete_board(user.id, board_type, slug)
    return Response(status_code=204)


@router.put("/favorites/threads/{thread_id}", status_code=204, dependencies=[Depends(require_csrf)])
async def put_favorite_thread(
    user: CurrentUserDependency,
    pool: PostgresPoolDependency,
    redis: RedisClientDependency,
    thread_id: Id,
) -> Response:
    await AccountFeaturesService(pool, redis).put_thread(user.id, thread_id, "threads")
    return Response(status_code=204)


@router.delete(
    "/favorites/threads/{thread_id}", status_code=204, dependencies=[Depends(require_csrf)]
)
async def delete_favorite_thread(
    user: CurrentUserDependency,
    pool: PostgresPoolDependency,
    redis: RedisClientDependency,
    thread_id: Id,
) -> Response:
    await AccountFeaturesService(pool, redis).delete_thread(user.id, thread_id, "threads")
    return Response(status_code=204)


@router.post("/favorites/import", status_code=204, dependencies=[Depends(require_csrf)])
async def import_favorites(
    user: CurrentUserDependency,
    pool: PostgresPoolDependency,
    redis: RedisClientDependency,
    payload: FavoritesImport,
) -> Response:
    await AccountFeaturesService(pool, redis).import_favorites(user.id, payload)
    return Response(status_code=204)


@router.get("/thread-subscriptions", response_model=AccountPage[FavoriteThreadRead])
async def subscriptions(
    user: CurrentUserDependency,
    pool: PostgresPoolDependency,
    redis: RedisClientDependency,
    limit: Limit = 20,
    cursor: Cursor = None,
) -> dict[str, Any]:
    return await AccountFeaturesService(pool, redis).page(user.id, "subscriptions", cursor, limit)


@router.put(
    "/thread-subscriptions/{thread_id}", status_code=204, dependencies=[Depends(require_csrf)]
)
async def put_subscription(
    user: CurrentUserDependency,
    pool: PostgresPoolDependency,
    redis: RedisClientDependency,
    thread_id: Id,
) -> Response:
    await AccountFeaturesService(pool, redis).put_thread(user.id, thread_id, "subscriptions")
    return Response(status_code=204)


@router.delete(
    "/thread-subscriptions/{thread_id}", status_code=204, dependencies=[Depends(require_csrf)]
)
async def delete_subscription(
    user: CurrentUserDependency,
    pool: PostgresPoolDependency,
    redis: RedisClientDependency,
    thread_id: Id,
) -> Response:
    await AccountFeaturesService(pool, redis).delete_thread(user.id, thread_id, "subscriptions")
    return Response(status_code=204)


@router.get("/notifications", response_model=AccountPage[NotificationRead])
async def notifications(
    user: CurrentUserDependency,
    pool: PostgresPoolDependency,
    redis: RedisClientDependency,
    limit: Limit = 20,
    cursor: Cursor = None,
) -> dict[str, Any]:
    return await AccountFeaturesService(pool, redis).page(user.id, "notifications", cursor, limit)


@router.get("/notifications/unread-count", response_model=UnreadCount)
async def unread_count(
    user: CurrentUserDependency,
    pool: PostgresPoolDependency,
    redis: RedisClientDependency,
) -> dict[str, int]:
    return {"count": await AccountFeaturesService(pool, redis).count(user.id)}


@router.post("/notifications/read-all", status_code=204, dependencies=[Depends(require_csrf)])
async def read_all(
    user: CurrentUserDependency,
    pool: PostgresPoolDependency,
    redis: RedisClientDependency,
) -> Response:
    await AccountFeaturesService(pool, redis).read(user.id, None)
    return Response(status_code=204)


@router.post(
    "/notifications/{notification_id}/read", status_code=204, dependencies=[Depends(require_csrf)]
)
async def read_notification(
    user: CurrentUserDependency,
    pool: PostgresPoolDependency,
    redis: RedisClientDependency,
    notification_id: Id,
) -> Response:
    await AccountFeaturesService(pool, redis).read(user.id, notification_id)
    return Response(status_code=204)
