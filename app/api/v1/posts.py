"""публичное чтение постов и self-delete ответов"""

import asyncio
from typing import Annotated
from uuid import UUID

from asyncpg import QueryCanceledError
from fastapi import APIRouter, Header, HTTPException, Path, Query, Request, Response
from pydantic import ValidationError
from redis.exceptions import RedisError

from app.api.dependencies import (
    IpBansRepositoryDependency,
    OptionalCurrentUserDependency,
    SelfDeleteServiceDependency,
    SpamServiceDependency,
    ThreadsServiceDependency,
    check_ip_bans,
    get_client_ip,
    require_csrf,
)
from app.core.pagination import MAX_PUBLIC_ID, decode_backlink_cursor
from app.schemas.threads import (
    BacklinkBatchRequest,
    BacklinkBatchResponse,
    PostBacklinksResponse,
    PublicationReceipt,
    PublicPost,
    SelfDeleteRequest,
)
from app.services.self_delete import SelfDeleteError

router = APIRouter(prefix="/posts", tags=["posts"])

# тело читается с ограничением размера вручную, поэтому схему добавляем явно
_batch_schema = BacklinkBatchRequest.model_json_schema()
_batch_schema["properties"]["targets"]["items"] = _batch_schema.pop("$defs")["BacklinkTarget"]


@router.post(
    "/backlinks/check",
    response_model=BacklinkBatchResponse,
    openapi_extra={"requestBody": {"required": True, "content": {
        "application/json": {"schema": _batch_schema},
    }}},
)
async def check_backlinks(
    request: Request,
    response: Response,
    service: ThreadsServiceDependency,
    spam: SpamServiceDependency,
) -> BacklinkBatchResponse:
    """проверить публичные обратные ссылки, передав checkpoint в теле"""

    headers = {"Cache-Control": "no-store"}
    response.headers.update(headers)
    try:
        async with asyncio.timeout(2):
            await spam.check_backlinks_batch_limit(get_client_ip(request))
            if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != (
                "application/json"
            ):
                raise HTTPException(415, detail="expected application/json")
            body = bytearray()
            async for chunk in request.stream():
                if len(body) + len(chunk) > 4096:
                    raise HTTPException(413, detail="request body too large")
                body.extend(chunk)
            batch = BacklinkBatchRequest.model_validate_json(body)
            return await service.list_backlinks_batch(batch)
    except ValidationError:
        raise HTTPException(422, detail="invalid backlinks batch", headers=headers) from None
    except (TimeoutError, QueryCanceledError, RedisError):
        raise HTTPException(503, detail="backlinks check unavailable", headers=headers) from None
    except HTTPException as error:
        error.headers = {**(error.headers or {}), **headers}
        raise


@router.get("/publication-status", response_model=PublicationReceipt)
async def publication_status(
    response: Response,
    service: ThreadsServiceDependency,
    current_user: OptionalCurrentUserDependency,
    key: Annotated[UUID, Header(alias="X-Publication-Key")],
) -> PublicationReceipt:
    """подтвердить отправку без передачи секрета в url"""

    response.headers["Cache-Control"] = "no-store"
    receipt = await service.get_publication(key, current_user)
    if receipt is None:
        raise HTTPException(status_code=404, detail="publication not found",
                            headers={"Cache-Control": "no-store"})
    return receipt


@router.get("/{post_id}", response_model=PublicPost)
async def get_post(
    post_id: Annotated[int, Path(ge=1, le=MAX_PUBLIC_ID)],
    threads_service: ThreadsServiceDependency,
) -> PublicPost:
    """прочитать один видимый пост"""

    post = await threads_service.get_post(post_id)
    if post is None:
        raise HTTPException(status_code=404, detail="post not found")
    return post


@router.get("/{post_id}/backlinks", response_model=PostBacklinksResponse)
async def list_backlinks(
    post_id: Annotated[int, Path(ge=1, le=MAX_PUBLIC_ID)],
    threads_service: ThreadsServiceDependency,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    cursor: str | None = None,
) -> PostBacklinksResponse:
    """прочитать страницу видимых ответивших постов"""

    backlinks = await threads_service.list_backlinks(
        post_id, decode_backlink_cursor(cursor, post_id), limit
    )
    if backlinks is None:
        raise HTTPException(status_code=404, detail="post not found")
    return backlinks


@router.delete("/{post_id}", status_code=204)
async def self_delete_post(
    request: Request,
    post_id: int,
    deletion: SelfDeleteRequest,
    service: SelfDeleteServiceDependency,
    ip_bans_repository: IpBansRepositoryDependency,
    spam_service: SpamServiceDependency,
    current_user: OptionalCurrentUserDependency,
) -> None:
    """удалить свой не-op ответ по session или анонимному deletion password"""

    await check_ip_bans(request, ip_bans_repository)
    if current_user is not None:
        await require_csrf(request)
    elif deletion.deletion_password is not None:
        try:
            await spam_service.check_deletion_password_limit(get_client_ip(request), post_id)
        except HTTPException as exc:
            if exc.status_code != 429:
                raise
            raise HTTPException(
                status_code=429,
                detail={"code": "deletion_password_rate_limited"},
                headers=exc.headers,
            ) from exc
    try:
        deleted = await service.delete_post(post_id, current_user, deletion.deletion_password)
    except SelfDeleteError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"code": exc.code}) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="post not found")
