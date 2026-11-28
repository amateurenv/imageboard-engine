"""выдача готовых производных через внутренний маршрут nginx"""

from fastapi import APIRouter, HTTPException, Response

from app.api.dependencies import MediaDeliveryServiceDependency, OptionalCurrentUserDependency

router = APIRouter(prefix="/media", tags=["media-delivery"])


@router.head("/{public_key}/{asset_kind}", operation_id="head_media_derivative")
@router.get("/{public_key}/{asset_kind}", operation_id="get_media_derivative")
async def get_media_derivative(
    public_key: str,
    asset_kind: str,
    service: MediaDeliveryServiceDependency,
    current_user: OptionalCurrentUserDependency,
) -> Response:
    """проверить доступ в postgresql и передать nginx только internal путь"""

    delivery = await service.resolve(public_key, asset_kind, current_user)
    if delivery is None:
        # одинаковый 404 не раскрывает существование key, состояние или причину закрытия
        raise HTTPException(
            status_code=404, detail="media not found", headers={"Cache-Control": "no-store"}
        )
    return Response(
        status_code=200,
        media_type=delivery.content_type,
        headers={
            "X-Accel-Redirect": delivery.accel_path,
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "inline",
            "Cache-Control": delivery.cache_control,
        },
    )
