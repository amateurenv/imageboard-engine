"""публичная доступность и маскирование выключенных показателей"""

import json

from asyncpg import Pool

from app.repositories.statistics import (
    StatisticsRepository,
    global_statistics_settings,
)
from app.repositories.users import UserRecord, UsersRepository
from app.schemas.statistics import StatisticsOverrides


class StatisticsService:
    def __init__(self, pool: Pool) -> None:
        self.pool = pool
        self.repository = StatisticsRepository(pool)

    async def public_board_rates(self) -> dict:
        async with self.pool.acquire() as connection, connection.transaction():
            await self.repository.shared_access(connection)
            settings = await global_statistics_settings(connection)
            return await self.repository.public_rates(
                connection, settings.activity_window_hours, settings.show_speed,
            )

    async def get(self, slug: str | None = None, kind: str = "public") -> dict | None:
        async with self.pool.acquire() as connection, connection.transaction():
            # после ожидания каждый следующий statement получает свежий snapshot read committed
            await self.repository.shared_access(connection)
            settings = (await global_statistics_settings(connection)).model_dump()
            identity = None
            if slug is not None:
                board = await self.repository.resolve(connection, slug, kind)
                if board is None:
                    return None
                identity = board["id"]
                overrides = StatisticsOverrides.model_validate_json(board["statistics_overrides"])
                settings.update(overrides.model_dump(exclude_none=True))
            data = await self.repository.snapshot(
                connection, identity, settings["activity_window_hours"]
            )
            if not settings["show_historical"]:
                data["historical_posts"] = None
            if not settings["show_speed"]:
                data["posts_per_hour"] = None
            return data

    async def configure(self, slug: str, kind: str, actor: UserRecord,
                        update: StatisticsOverrides | None = None) -> StatisticsOverrides | None:
        async with self.pool.acquire() as connection, connection.transaction():
            # блокировка строки предшествует эксклюзивному барьеру триггера, как в UPDATE boards
            row = await self.repository.lock_board(connection, slug, kind)
            if row is None:
                return None
            allowed = actor.role in {"owner", "admin"} if kind == "public" else (
                actor.id == row["owner_user_id"] or actor.role in {"owner", "admin", "moderator"}
            )
            if not allowed:
                raise PermissionError("statistics settings forbidden")
            values = json.loads(row["statistics_overrides"])
            if update is not None:
                changes = update.model_dump(exclude_unset=True)
                await self.repository.save_overrides(connection, row["id"], changes)
                await UsersRepository(self.pool).log_moderation_in_transaction(
                    connection, actor.id, "update_statistics_settings", "board", row["id"],
                    metadata=changes,
                )
                values.update(changes)
            return StatisticsOverrides.model_validate(values)
