"""выдача одноразовых прав подготовки media без upload маршрута"""

from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Response

from app.api.dependencies import OptionalCurrentUserDependency, PostingClaimsServiceDependency
from app.schemas.posting_claims import ClaimMediaStatus, PostingClaimCreateResponse
from app.services.media_policy import MediaPolicyError
from app.services.posting_claims import PostingClaimError
from app.services.posting_policy import PostingPermissionError

router = APIRouter(prefix="/boards", tags=["posting-claims"])


@router.get("/{slug}/attachment-limit")
async def get_attachment_limit(
    slug: str, service: PostingClaimsServiceDependency,
) -> dict[str, int]:
    """показать действующий лимит до подготовки вложений"""

    try:
        return {"max_attachments": await service.attachment_limit(slug)}
    except PostingClaimError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"code": exc.code}) from exc


@router.get("/{slug}/posting-claims/status", response_model=list[ClaimMediaStatus])
async def get_claim_status(
    slug: str,
    response: Response,
    service: PostingClaimsServiceDependency,
    current_user: OptionalCurrentUserDependency,
    token: Annotated[str, Header(alias="X-Posting-Claim", min_length=1, max_length=128)],
) -> list[ClaimMediaStatus]:
    """проверить готовность вложений без выдачи внутренних данных"""

    response.headers["Cache-Control"] = "no-store"
    result = await service.get_media_status(slug, token, current_user)
    if result is None:
        raise HTTPException(status_code=404, detail={"code": "posting_claim_invalid"},
                            headers={"Cache-Control": "no-store"})
    return result


@router.post("/{slug}/posting-claims", response_model=PostingClaimCreateResponse, status_code=201)
async def create_posting_claim(
    slug: str,
    service: PostingClaimsServiceDependency,
    current_user: OptionalCurrentUserDependency,
) -> PostingClaimCreateResponse:
    """выдать token для одного будущего поста без создания файла"""

    try:
        token, claim = await service.create(slug, current_user)
    except PostingPermissionError as exc:
        raise HTTPException(
            status_code=exc.http_status,
            detail={"code": exc.code.value, "message": str(exc)},
        ) from exc
    except MediaPolicyError as exc:
        raise HTTPException(status_code=exc.http_status, detail=exc.to_detail()) from exc
    except PostingClaimError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"code": exc.code}) from exc
    return PostingClaimCreateResponse(
        token=token, expires_at=claim.expires_at, max_attachments=claim.max_attachments
    )
