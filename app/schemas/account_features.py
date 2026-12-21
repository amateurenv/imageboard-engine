"""схемы избранного и личных уведомлений"""

from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator


class FavoriteBoardInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    board_type: Literal["public", "profile"]
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$")


class FavoritesImport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    boards: list[FavoriteBoardInput] = Field(default_factory=list, max_length=50)
    threads: list[StrictInt] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def validate_batch(self) -> Self:
        if len(self.boards) + len(self.threads) > 50:
            raise ValueError("maximum 50 items")
        if any(value < 1 or value > 2**63 - 1 for value in self.threads):
            raise ValueError("invalid thread id")
        return self


class FavoriteBoardRead(BaseModel):
    board_type: Literal["public", "profile"]
    slug: str
    title: str
    canonical_url: str
    is_nsfw: bool


class FavoriteThreadRead(BaseModel):
    thread_id: int
    board_type: Literal["public", "profile"]
    slug: str
    thread_number: int
    canonical_url: str
    is_archived: bool


class NotificationRead(BaseModel):
    id: int
    post_id: int
    canonical_url: str
    is_archived: bool
    reasons: list[Literal["op_reply", "reference", "subscription"]]
    created_at: datetime
    read_at: datetime | None


class AccountPage[T](BaseModel):
    items: list[T]
    next_cursor: str | None


class UnreadCount(BaseModel):
    count: int
