"""настройки, рейтинг и медиа читаются одним согласованным снимком"""

from asyncpg import Pool

from app.core.post_markup import visible_excerpt
from app.core.urls import thread_canonical_url
from app.repositories.popular import popular_configuration, ranked_threads
from app.repositories.threads import ThreadsRepository
from app.schemas.media import PublicMediaUrls
from app.schemas.popular import PopularItem, PopularResponse


class PopularService:
    def __init__(self, pool: Pool) -> None:
        self.pool = pool

    async def get(self) -> PopularResponse:
        async with self.pool.acquire() as connection:
            async with connection.transaction(isolation="repeatable_read", readonly=True):
                as_of = await connection.fetchval("SELECT statement_timestamp()")
                configuration, statistics = await popular_configuration(connection)
                if not configuration.enabled:
                    return PopularResponse(
                        enabled=False, window_hours=statistics.activity_window_hours,
                        as_of=as_of, items=[],
                    )
                rows = await ranked_threads(
                    connection, as_of, statistics.activity_window_hours, configuration.limit
                )
                media = await ThreadsRepository(self.pool).get_public_media_for_posts(
                    [row["op_id"] for row in rows], connection,
                )
                items = []
                for row in rows:
                    preview = next((item for item in media.get(row["op_id"], ())
                                    if item.media_kind in {"image", "video", "video_note"}
                                    or item.media_kind == "sticker" and item.is_animation), None)
                    items.append(PopularItem(
                        id=row["id"], board_slug=row["board_slug"], board_title=row["board_title"],
                        canonical_url=thread_canonical_url(
                            "public", row["board_slug"], row["thread_number"]
                        ),
                        subject=row["subject"], excerpt=visible_excerpt(row["body"]),
                        reply_count=row["reply_count"],
                        preview=PublicMediaUrls(
                            media_kind=preview.media_kind,
                            preview_url=f"/media/{preview.public_key}/preview",
                        ) if preview else None,
                    ))
                return PopularResponse(enabled=True, window_hours=statistics.activity_window_hours,
                                       as_of=as_of, items=items)
