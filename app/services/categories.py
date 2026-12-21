"""операции категорий с атомарным аудитом"""

from asyncpg import Pool

from app.repositories.categories import CategoriesRepository
from app.repositories.users import UsersRepository
from app.schemas.categories import CategoryInput, CategoryManagement


class CategoriesService:
    def __init__(self, pool: Pool) -> None:
        self.pool = pool
        self.categories = CategoriesRepository(pool)
        self.users = UsersRepository(pool)

    async def list_categories(self) -> list[CategoryManagement]:
        return [CategoryManagement(**dict(row)) for row in await self.categories.list_categories()]

    async def save(self, actor_id: int, data: CategoryInput,
                   category_id: int | None = None) -> CategoryManagement | None:
        async with self.pool.acquire() as conn, conn.transaction():
            if category_id is None:
                row = await self.categories.create(conn, data.title, data.position)
                action = "create_category"
            else:
                row = await self.categories.update(conn, category_id, data.title, data.position)
                action = "update_category"
            if row is None:
                return None
            await self.users.log_moderation_in_transaction(
                conn, actor_id, action, "category", row["id"],
                metadata={"title": data.title, "position": data.position},
            )
            return CategoryManagement(**dict(row))

    async def delete(self, actor_id: int, category_id: int) -> bool:
        async with self.pool.acquire() as conn, conn.transaction():
            if await self.categories.delete(conn, category_id) is None:
                return False
            await self.users.log_moderation_in_transaction(
                conn, actor_id, "delete_category", "category", category_id
            )
            return True

    async def assign(self, actor_id: int, slug: str, category_id: int | None) -> bool:
        async with self.pool.acquire() as conn, conn.transaction():
            if category_id is not None and not await self.categories.lock_category(
                conn, category_id
            ):
                return False
            board_id = await self.categories.assign(conn, slug, category_id)
            if board_id is None:
                return False
            await self.users.log_moderation_in_transaction(
                conn, actor_id, "assign_board_category", "board", board_id,
                metadata={"category_id": category_id},
            )
            return True
