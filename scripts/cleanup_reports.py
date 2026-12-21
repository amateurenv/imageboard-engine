"""очистка жалоб по срокам хранения"""

import argparse
import asyncio

from app.core.config import get_settings
from app.core.database import close_postgres_pool, create_postgres_pool
from app.core.maintenance import Maintenance
from app.repositories.reports import cleanup_reports


async def cleanup(limit: int) -> None:
    settings = get_settings()
    with Maintenance(
        settings.media_storage_root, require_mount=settings.app_env == "production"
    ).write() as allowed:
        if not allowed:
            print("report cleanup paused during backup")
            return
        pool = await create_postgres_pool(settings)
        try:
            async with pool.acquire() as connection, connection.transaction():
                expired, deleted = await cleanup_reports(connection, limit)
                print(f"expired reports: {expired}, deleted reports: {deleted}")
        finally:
            await close_postgres_pool(pool)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=1000, choices=range(1, 10001))
    asyncio.run(cleanup(parser.parse_args().limit))
