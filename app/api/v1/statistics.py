"""чтение снимков и точечные настройки существующих ресурсов"""

from fastapi import APIRouter, Depends, HTTPException, Response

from app.api.dependencies import CurrentUserDependency, PostgresPoolDependency, require_csrf
from app.schemas.statistics import (
    BoardPostingRates,
    SiteStatisticsSnapshot,
    StatisticsOverrides,
    StatisticsSnapshot,
)
from app.services.statistics import StatisticsService

router = APIRouter()


@router.get("/site/board-posting-rates", response_model=BoardPostingRates)
async def board_posting_rates(response: Response, pool: PostgresPoolDependency):
    response.headers["Cache-Control"] = "no-store"
    try:
        return await StatisticsService(pool).public_board_rates()
    except TimeoutError as exc:
        raise HTTPException(
            503, detail="statistics temporarily unavailable", headers={"Cache-Control": "no-store"}
        ) from exc


async def public(pool, slug=None, kind="public"):
    try:
        data = await StatisticsService(pool).get(slug, kind)
    except TimeoutError as exc:
        raise HTTPException(
            503, detail="statistics temporarily unavailable", headers={"Cache-Control": "no-store"}
        ) from exc
    if data is None:
        raise HTTPException(404, detail="board not found", headers={"Cache-Control": "no-store"})
    return data


@router.get("/site/statistics", response_model=SiteStatisticsSnapshot)
async def site_statistics(response: Response, pool: PostgresPoolDependency):
    response.headers["Cache-Control"] = "no-store"
    return await public(pool)


@router.get("/boards/{slug}/statistics", response_model=StatisticsSnapshot)
async def board_statistics(slug: str, response: Response, pool: PostgresPoolDependency):
    response.headers["Cache-Control"] = "no-store"
    return await public(pool, slug)


@router.get("/profiles/{handle}/statistics", response_model=StatisticsSnapshot)
async def profile_statistics(handle: str, response: Response, pool: PostgresPoolDependency):
    response.headers["Cache-Control"] = "no-store"
    return await public(pool, handle.lower(), "profile")


async def configure(pool, slug, kind, actor, update=None):
    try:
        result = await StatisticsService(pool).configure(slug, kind, actor, update)
    except PermissionError as exc:
        raise HTTPException(403, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(404, detail="board not found")
    return result


@router.get("/admin/boards/{slug}/statistics", response_model=StatisticsOverrides)
async def read_board_statistics(slug: str, pool: PostgresPoolDependency,
                                actor: CurrentUserDependency):
    return await configure(pool, slug, "public", actor)


@router.patch("/admin/boards/{slug}/statistics", response_model=StatisticsOverrides,
              dependencies=[Depends(require_csrf)])
async def update_board_statistics(slug: str, update: StatisticsOverrides,
                                  pool: PostgresPoolDependency, actor: CurrentUserDependency):
    return await configure(pool, slug, "public", actor, update)


@router.get("/profiles/{handle}/statistics/settings", response_model=StatisticsOverrides)
async def read_profile_statistics(handle: str, pool: PostgresPoolDependency,
                                  actor: CurrentUserDependency):
    return await configure(pool, handle.lower(), "profile", actor)


@router.patch("/profiles/{handle}/statistics/settings", response_model=StatisticsOverrides,
              dependencies=[Depends(require_csrf)])
async def update_profile_statistics(handle: str, update: StatisticsOverrides,
                                    pool: PostgresPoolDependency, actor: CurrentUserDependency):
    return await configure(pool, handle.lower(), "profile", actor, update)
