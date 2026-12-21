"""загрузка ограниченного тела и выдача только текущего нормализованного PNG"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from starlette.concurrency import run_in_threadpool

from app.api.dependencies import (
    CurrentUserDependency,
    IpBansRepositoryDependency,
    OwnerUserDependency,
    PostgresPoolDependency,
    SpamServiceDependency,
    check_ip_bans,
    get_client_ip,
    require_csrf,
)
from app.api.media_ingress import MediaIngressRoute
from app.services.branding import (
    BANNER_LIMIT,
    BrandingFiles,
    authorize_banner,
    banner_board,
    banner_file,
    banner_url,
    branding_paths,
    branding_url,
    change_banner,
    change_branding,
)

router = APIRouter()
banner_upload_router = APIRouter(route_class=MediaIngressRoute)
Kind = Literal["logo", "favicon"]


@router.put("/admin/site/branding/{kind}", status_code=204, dependencies=[Depends(require_csrf)])
async def upload_branding(kind: Kind, request: Request, pool: PostgresPoolDependency,
                          owner: OwnerUserDependency) -> None:
    limit = 2 * 1024 * 1024 if kind == "logo" else 512 * 1024
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > limit:
            raise HTTPException(413, detail="branding_file_too_large")
        data.extend(chunk)
    try:
        await change_branding(pool, BrandingFiles(request.app.state.media_storage_root),
                              kind, owner.id, bytes(data))
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(503, detail="branding_storage_unavailable") from exc


@router.delete("/admin/site/branding/{kind}", status_code=204, dependencies=[Depends(require_csrf)])
async def delete_branding(kind: Kind, request: Request, pool: PostgresPoolDependency,
                          owner: OwnerUserDependency) -> None:
    try:
        await change_branding(pool, BrandingFiles(request.app.state.media_storage_root),
                              kind, owner.id, None)
    except OSError as exc:
        raise HTTPException(503, detail="branding_storage_unavailable") from exc


@router.get("/site/branding/{name}")
async def get_branding(name: str, request: Request, pool: PostgresPoolDependency) -> Response:
    paths = await branding_paths(pool)
    if "/api/v1/site/branding/" + name not in {branding_url(path) for path in paths.values()}:
        raise HTTPException(404, detail="branding not found")
    try:
        data = await run_in_threadpool(
            BrandingFiles(request.app.state.media_storage_root).read, name
        )
    except OSError as exc:
        raise HTTPException(404, detail="branding not found") from exc
    return Response(data, media_type="image/png",
                    headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


@router.get("/board-banners/{slug}")
async def get_board_banner_metadata(
    slug: str, response: Response, pool: PostgresPoolDependency,
) -> dict[str, object]:
    board = await banner_board(pool, slug.lower())
    if board is None:
        raise HTTPException(404, detail="board_not_found")
    response.headers["Cache-Control"] = "no-store"
    return {"url": banner_url(board["slug"], board["banner_version"]), "width": 1600, "height": 400}


@router.get("/board-banners/{slug}/{version}.jpg")
async def get_board_banner(
    slug: str, version: str, request: Request, pool: PostgresPoolDependency,
) -> Response:
    board = await banner_board(pool, slug.lower())
    if board is None or board["banner_version"] is None or board["banner_version"].hex != version:
        raise HTTPException(404, detail="banner_not_found")
    try:
        data = await run_in_threadpool(
            BrandingFiles(request.app.state.media_storage_root).read,
            banner_file(board["id"], board["banner_version"]),
        )
    except OSError as exc:
        raise HTTPException(404, detail="banner_not_found") from exc
    return Response(data, media_type="image/jpeg", headers={
        "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store",
    })


@banner_upload_router.put(
    "/board-banners/{slug}", status_code=204, dependencies=[Depends(require_csrf)],
)
async def upload_board_banner(
    slug: str, request: Request, pool: PostgresPoolDependency, actor: CurrentUserDependency,
    spam: SpamServiceDependency, bans: IpBansRepositoryDependency,
) -> None:
    if getattr(request.app.state, "media_quota", None) is None:
        raise HTTPException(503, detail="media_ingress_unavailable")
    slug = slug.lower()
    board = await banner_board(pool, slug)
    if board is None:
        raise HTTPException(404, detail="board_not_found")
    try:
        authorize_banner(board, actor, deleting=False, reason=None)
    except PermissionError as exc:
        raise HTTPException(403, detail=str(exc)) from exc
    await check_ip_bans(request, bans)
    await spam.check_media_upload_limit(get_client_ip(request), slug)
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > BANNER_LIMIT:
            raise HTTPException(413, detail="banner_file_too_large")
        data.extend(chunk)
    try:
        await change_banner(pool, BrandingFiles(request.app.state.media_storage_root),
                            slug, actor, bytes(data), None)
    except PermissionError as exc:
        raise HTTPException(403, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(503, detail="branding_storage_unavailable") from exc


@router.delete("/board-banners/{slug}", status_code=204, dependencies=[Depends(require_csrf)])
async def delete_board_banner(
    slug: str, request: Request, pool: PostgresPoolDependency, actor: CurrentUserDependency,
    reason: Annotated[str | None, Query(max_length=500)] = None,
) -> None:
    try:
        await change_banner(pool, BrandingFiles(request.app.state.media_storage_root),
                            slug.lower(), actor, None, reason)
    except PermissionError as exc:
        raise HTTPException(403, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(503, detail="branding_storage_unavailable") from exc


router.include_router(banner_upload_router)
