"""гостевой рейтинг без http-кеша ранее доступного содержимого"""

from fastapi import APIRouter, Response

from app.api.dependencies import PostgresPoolDependency
from app.schemas.popular import PopularResponse
from app.services.popular import PopularService

router = APIRouter()


@router.get("/site/popular", response_model=PopularResponse)
async def popular(pool: PostgresPoolDependency, response: Response) -> PopularResponse:
    response.headers["Cache-Control"] = "no-store"
    return await PopularService(pool).get()
