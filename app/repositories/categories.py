"""запросы категорий и принадлежности досок"""

from asyncpg import Connection, Pool, Record


class CategoriesRepository:
    def __init__(self, pool: Pool) -> None:
        self.pool = pool

    async def list_categories(self) -> list[Record]:
        return list(await self.pool.fetch(
            "SELECT id, title, position FROM board_categories ORDER BY position, id"
        ))

    async def create(self, conn: Connection, title: str, position: int) -> Record:
        row = await conn.fetchrow(
            "INSERT INTO board_categories (title, position) VALUES ($1, $2) "
            "RETURNING id, title, position", title, position,
        )
        assert row is not None
        return row

    async def update(self, conn: Connection, category_id: int, title: str,
                     position: int) -> Record | None:
        return await conn.fetchrow(
            "UPDATE board_categories SET title=$2, position=$3 WHERE id=$1 "
            "RETURNING id, title, position", category_id, title, position,
        )

    async def delete(self, conn: Connection, category_id: int) -> int | None:
        return await conn.fetchval(
            "DELETE FROM board_categories WHERE id=$1 RETURNING id", category_id
        )

    async def lock_category(self, conn: Connection, category_id: int) -> bool:
        return bool(await conn.fetchval(
            "SELECT id FROM board_categories WHERE id=$1 FOR KEY SHARE", category_id
        ))

    async def assign(self, conn: Connection, slug: str, category_id: int | None) -> int | None:
        return await conn.fetchval(
            "UPDATE boards SET category_id=$2 WHERE slug=$1 AND board_type='public' RETURNING id",
            slug, category_id,
        )
