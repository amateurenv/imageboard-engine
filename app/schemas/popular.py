"""ограниченная публичная карточка без исторических и служебных показателей"""

from datetime import datetime

from pydantic import BaseModel

from app.schemas.media import PublicMediaUrls


class PopularItem(BaseModel):
    id: int
    board_slug: str
    board_title: str
    canonical_url: str
    subject: str
    excerpt: str
    preview: PublicMediaUrls | None = None
    reply_count: int


class PopularResponse(BaseModel):
    enabled: bool
    window_hours: int
    as_of: datetime
    items: list[PopularItem]
