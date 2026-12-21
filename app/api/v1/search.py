"""единый публичный поиск для сайта и клиентов"""

from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request, Response

from app.api.dependencies import PostgresPoolDependency, RedisClientDependency, get_client_ip
from app.schemas.search import SearchAll, SearchGroup
from app.services.search import SearchService

router = APIRouter(tags=["search"])


@router.get("/search", response_model=SearchAll | SearchGroup)
@router.get("/search/", response_model=SearchAll | SearchGroup, include_in_schema=False)
async def search(
    request: Request, response: Response, pool: PostgresPoolDependency,
    redis: RedisClientDependency, q: Annotated[str, Query(max_length=400)],
    scope: Literal["global", "board"] = "global",
    board_type: Literal["public", "profile"] | None = None,
    board: Annotated[str | None, Query(max_length=63)] = None,
    type: Literal["all", "boards", "users", "threads", "comments"] = "all",
    limit: Annotated[int | None, Query(ge=1, le=50)] = None,
    cursor: Annotated[str | None, Query(max_length=1024)] = None,
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return await SearchService(pool, redis).search(
        query=q, scope=scope, board_type=board_type, board=board, category=type,
        limit=limit, cursor=cursor, ip=get_client_ip(request),
    )
