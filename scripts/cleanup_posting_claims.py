"""очистка истёкших неиспользованных posting claims"""

import asyncio

from app.core.config import get_settings
from app.core.database import close_postgres_pool, create_postgres_pool
from app.core.maintenance import Maintenance
from app.repositories.posting_claims import PostingClaimsRepository


async def cleanup_posting_claims() -> None:
    """удалить только db-записи expired claims и их unattached media"""

    settings = get_settings()
    maintenance = Maintenance(
        settings.media_storage_root, require_mount=settings.app_env == "production",
    )
    with maintenance.write() as allowed:
        if not allowed:
            print("posting claims cleanup paused during backup")
            return
        pool = await create_postgres_pool(settings)
        try:
            deleted = await PostingClaimsRepository(pool).cleanup_expired()
            print(f"deleted expired posting claims: {deleted}")
        finally:
            await close_postgres_pool(pool)


if __name__ == "__main__":
    asyncio.run(cleanup_posting_claims())
