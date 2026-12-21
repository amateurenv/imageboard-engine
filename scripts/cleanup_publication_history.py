"""пакетная очистка с резервом для минутных статистических снимков"""

import argparse
import asyncio
from datetime import datetime

from app.core.config import get_settings
from app.core.database import close_postgres_pool, create_postgres_pool
from app.core.maintenance import Maintenance
from app.repositories.publication_history import prune_publication_facts


async def cleanup(before: datetime | None, limit: int) -> None:
    settings = get_settings()
    with Maintenance(
        settings.media_storage_root, require_mount=settings.app_env == "production"
    ).write() as allowed:
        if not allowed:
            print("history cleanup paused during backup")
            return
        pool = await create_postgres_pool(settings)
        try:
            if before is None:
                before = await pool.fetchval(
                    "SELECT clock_timestamp() - interval '168 hours 10 minutes'"
                )
            print(await prune_publication_facts(pool, before=before, limit=limit))
        finally:
            await close_postgres_pool(pool)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--before", type=datetime.fromisoformat)
    modes.add_argument("--automatic", action="store_true")
    parser.add_argument("--limit", type=int, default=1000)
    args = parser.parse_args()
    asyncio.run(cleanup(args.before, args.limit))
