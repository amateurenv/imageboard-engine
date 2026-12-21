"""ограниченная очистка истёкших личных уведомлений"""

import argparse
import asyncio

from app.core.config import get_settings
from app.core.database import close_postgres_pool, create_postgres_pool
from app.core.maintenance import Maintenance
from app.repositories.account_features import cleanup_expired_notifications


async def cleanup(limit: int) -> None:
    settings = get_settings()
    with Maintenance(
        settings.media_storage_root, require_mount=settings.app_env == "production"
    ).write() as allowed:
        if not allowed:
            print("notification cleanup paused during backup")
            return
        pool = await create_postgres_pool(settings)
        try:
            async with pool.acquire() as connection, connection.transaction():
                deleted = await cleanup_expired_notifications(connection, limit)
                print(f"deleted expired notifications: {deleted}")
        finally:
            await close_postgres_pool(pool)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--limit", type=int, default=1000, choices=range(1, 10001), metavar="1..10000"
    )
    args = parser.parse_args()
    asyncio.run(cleanup(args.limit))
