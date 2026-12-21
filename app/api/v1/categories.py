"""публичное чтение и управление категориями"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path

from app.api.dependencies import OwnerUserDependency, PostgresPoolDependency, require_csrf
from app.schemas.categories import Category, CategoryAssignment, CategoryInput, CategoryManagement
from app.services.categories import CategoriesService

router = APIRouter(tags=["categories"])
CategoryId = Annotated[int, Path(ge=1, le=9223372036854775807)]


@router.get("/categories", response_model=list[Category])
async def list_categories(pool: PostgresPoolDependency) -> list[CategoryManagement]:
    return await CategoriesService(pool).list_categories()


@router.get("/admin/categories", response_model=list[CategoryManagement])
async def admin_list_categories(
    pool: PostgresPoolDependency, owner: OwnerUserDependency
) -> list[CategoryManagement]:
    return await CategoriesService(pool).list_categories()


@router.post(
    "/admin/categories", response_model=CategoryManagement, dependencies=[Depends(require_csrf)]
)
async def create_category(data: CategoryInput, pool: PostgresPoolDependency,
                          owner: OwnerUserDependency) -> CategoryManagement | None:
    return await CategoriesService(pool).save(owner.id, data)


@router.put(
    "/admin/categories/{category_id}", response_model=CategoryManagement,
    dependencies=[Depends(require_csrf)],
)
async def update_category(
    category_id: CategoryId, data: CategoryInput, pool: PostgresPoolDependency,
    owner: OwnerUserDependency,
) -> CategoryManagement:
    result = await CategoriesService(pool).save(owner.id, data, category_id)
    if result is None:
        raise HTTPException(status_code=404, detail="category not found")
    return result


@router.delete(
    "/admin/categories/{category_id}", status_code=204, dependencies=[Depends(require_csrf)]
)
async def delete_category(
    category_id: CategoryId, pool: PostgresPoolDependency, owner: OwnerUserDependency
) -> None:
    if not await CategoriesService(pool).delete(owner.id, category_id):
        raise HTTPException(status_code=404, detail="category not found")


@router.put("/admin/boards/{slug}/category", status_code=204, dependencies=[Depends(require_csrf)])
async def assign_category(slug: str, data: CategoryAssignment, pool: PostgresPoolDependency,
                          owner: OwnerUserDependency) -> None:
    if not await CategoriesService(pool).assign(owner.id, slug, data.category_id):
        raise HTTPException(status_code=404, detail="board or category not found")
