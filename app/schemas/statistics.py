"""явные публичные показатели без внутренних идентификаторов и журнала"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class StatisticsOverrides(BaseModel):
    model_config = ConfigDict(extra="forbid")

    activity_window_hours: int | None = Field(default=None, ge=1, le=168)
    show_historical: bool | None = None
    show_speed: bool | None = None


class StatisticsSnapshot(BaseModel):
    historical_posts: int | None
    activity_posts: int | None
    window_hours: int
    posts_per_hour: float | None
    tracking_started_at: datetime
    history_complete: bool
    activity_complete: bool
    as_of: datetime
    generated_at: datetime


class SiteStatisticsSnapshot(StatisticsSnapshot):
    board_count: int


class BoardPostingRate(BaseModel):
    slug: str
    posts_per_hour: float | None = Field(ge=0)
    window_hours: int = Field(ge=1, le=168)
    activity_complete: bool


class BoardPostingRates(BaseModel):
    items: list[BoardPostingRate]
    as_of: datetime
    generated_at: datetime
