"""очередь жалоб и решения сотрудников"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response

from app.api.dependencies import (
    MediaDeliveryServiceDependency,
    ModeratorUserDependency,
    PostgresPoolDependency,
    require_csrf,
)
from app.schemas.reports import ReportDecision
from app.services.reports import decide_report, page_reports

router = APIRouter(prefix="/admin/reports", tags=["admin-reports"])


@router.get("/{report_id}/media/{public_key}/{asset_kind}")
async def report_media(
    report_id: Annotated[int, Path(ge=1, le=2**63 - 1)],
    public_key: str,
    asset_kind: str,
    user: ModeratorUserDependency,
    service: MediaDeliveryServiceDependency,
) -> Response:
    delivery = await service.resolve_report(report_id, public_key, asset_kind)
    if delivery is None:
        raise HTTPException(404, detail="media not found", headers={"Cache-Control": "no-store"})
    return Response(
        media_type=delivery.content_type,
        headers={
            "X-Accel-Redirect": delivery.accel_path,
            "Cache-Control": "no-store",
            "Content-Disposition": "inline",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("")
async def reports(
    response: Response,
    user: ModeratorUserDependency,
    pool: PostgresPoolDependency,
    status: Literal["open", "dismissed", "closed"] = "open",
    board_id: Annotated[int | None, Query(ge=1, le=2**63 - 1)] = None,
    target_type: Literal["thread", "post", "banner"] | None = None,
    reason: Literal["spam", "threats", "personal_data", "board_rules", "other"] | None = None,
    cursor: Annotated[str | None, Query(min_length=1, max_length=512)] = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 25,
) -> dict[str, object]:
    response.headers["Cache-Control"] = "no-store"
    return await page_reports(pool, status, board_id, target_type, reason, cursor, limit)


@router.post("/{report_id}/decision", status_code=204, dependencies=[Depends(require_csrf)])
async def decision(
    report_id: Annotated[int, Path(ge=1, le=2**63 - 1)],
    body: ReportDecision,
    request: Request,
    user: ModeratorUserDependency,
    pool: PostgresPoolDependency,
) -> Response:
    await decide_report(
        pool, user, report_id, body, getattr(request.app.state, "media_storage_root", None)
    )
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
