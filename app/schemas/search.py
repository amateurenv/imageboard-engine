"""публичные формы результатов поиска"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class SearchBoard(BaseModel):
    slug: str
    title: str
    canonical_url: str
    is_nsfw: bool


class SearchProfile(BaseModel):
    handle: str
    display_name: str
    canonical_url: str


class SearchBoardRef(BaseModel):
    type: Literal["public", "profile"]
    slug: str
    canonical_url: str


class SearchThread(BaseModel):
    board: SearchBoardRef
    thread_number: int
    canonical_url: str
    subject: str
    excerpt: str
    is_archived: bool
    created_at: datetime


class SearchComment(BaseModel):
    id: int
    board: SearchBoardRef
    thread_number: int
    canonical_url: str
    excerpt: str
    is_archived: bool
    created_at: datetime


type SearchItem = SearchBoard | SearchProfile | SearchThread | SearchComment


class SearchGroup(BaseModel):
    type: Literal["boards", "users", "threads", "comments"]
    items: list[SearchItem]
    next_cursor: str | None


class SearchAll(BaseModel):
    type: Literal["all"]
    groups: list[SearchGroup]
