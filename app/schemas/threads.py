"""формы запросов и ответов для тредов"""

from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.pagination import MAX_PUBLIC_ID
from app.schemas.media import PublicMediaUrls

BACKLINK_BATCH_LIMIT = 10
BACKLINK_PAGE_LIMIT = 20


class BacklinkTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    post_id: Annotated[int, Field(strict=True, ge=1, le=MAX_PUBLIC_ID)]
    after_id: Annotated[int, Field(strict=True, ge=0, le=MAX_PUBLIC_ID)] = 0


class BacklinkBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    targets: list[BacklinkTarget] = Field(min_length=1, max_length=BACKLINK_BATCH_LIMIT)

    @model_validator(mode="after")
    def unique_targets(self) -> Self:
        if len({target.post_id for target in self.targets}) != len(self.targets):
            raise ValueError("duplicate targets")
        return self


class BacklinkBatchPage(BaseModel):
    post_id: int
    available: bool
    items: list[int]
    next_after_id: int
    has_more: bool


class BacklinkBatchResponse(BaseModel):
    targets: list[BacklinkBatchPage]


class ThreadSummary(BaseModel):
    """тред в компактном списке доски"""

    id: int
    subject: str
    is_sticky: bool
    bumped_at: datetime
    canonical_url: str = ""


class ThreadDetail(ThreadSummary):
    """данные треда"""

    is_locked: bool
    is_archived: bool
    created_at: datetime


class PostSummary(BaseModel):
    """данные одного поста"""

    id: int
    # для анонимных постов (author_name пустой в базе) подставляется localization.anonymous_name
    author_name: str
    body: str
    created_at: datetime
    thread_canonical_url: str = ""
    media: list[PublicMediaUrls] = Field(default_factory=list)


class PostRead(PostSummary):
    """публичный пост со связями для экранов чтения"""

    reference_ids: list[int] = Field(default_factory=list)
    backlink_ids: list[int] = Field(default_factory=list)
    backlink_count: int = 0
    next_backlink_cursor: str | None = None
    author_profile_url: str | None = None


class PublicationReceipt(BaseModel):
    """подтверждение для клиента, потерявшего ответ на отправку"""

    post_id: int
    thread_id: int
    thread_canonical_url: str
    is_op: bool


class PublicPost(PostRead):
    """отдельный видимый пост"""

    is_op: bool


class PostBacklinksResponse(BaseModel):
    """страница обратных ссылок на пост"""

    items: list[int]
    next_cursor: str | None = None


class ThreadPreview(ThreadDetail):
    """тред в ленте доски"""

    op: PostRead | None
    replies: list[PostRead]
    reply_count: int


class ThreadListResponse(BaseModel):
    """ответ со списком тредов доски"""

    items: list[ThreadSummary] = Field(default_factory=list)
    next_cursor: str | None = None


class ThreadFeedResponse(BaseModel):
    """ответ с предпросмотром тредов доски"""

    items: list[ThreadPreview] = Field(default_factory=list)
    next_cursor: str | None = None


class ThreadWithPosts(BaseModel):
    """новый тред и его первый пост"""

    thread: ThreadDetail
    posts: list[PostSummary]


class ThreadPageResponse(BaseModel):
    """страница треда с OP и частью ответов"""

    thread: ThreadDetail

    # у старого пустого треда может не быть поста
    op: PostRead | None

    # ответы идут по времени от старого к новому
    replies: list[PostRead] = Field(default_factory=list)

    # cursor для более старых ответов, null если они закончились
    next_cursor: str | None = None


class ThreadCreate(BaseModel):
    """создать тред вместе с первым постом"""

    # публичная форма не принимает staff-поля вроде is_sticky
    model_config = ConfigDict(extra="forbid")

    # заголовок треда, пустой допустим
    subject: str = Field(default="", max_length=1000)

    # имя автора, пустое или None - анонимно
    author_name: str | None = Field(default=None, max_length=500)
    author_mode: Literal["anonymous", "profile"] | None = None
    publication_key: UUID | None = None
    expected_actor_id: int | None = Field(default=None, gt=0)

    # тред без первого поста не создаём
    body: str = Field(min_length=1, max_length=100000)

    # аноним хранит пароль только для будущего self-delete, не для входа
    deletion_password: str | None = None
    posting_claim_token: str | None = None
    media_ids: list[int] = Field(default_factory=list, max_length=20)


class PostCreate(BaseModel):
    """создать пост в треде (данные из запроса)"""

    # неизвестные поля в публичном запросе считаются ошибкой
    model_config = ConfigDict(extra="forbid")

    # пустое имя автора заменяется именем анонима
    author_name: str | None = Field(default=None, max_length=500)
    author_mode: Literal["anonymous", "profile"] | None = None
    publication_key: UUID | None = None
    expected_actor_id: int | None = Field(default=None, gt=0)
    # без медиа пустой текст не имеет смысла
    body: str = Field(min_length=1, max_length=100000)

    # для анонима обязателен, для вошедшего пользователя намеренно игнорируется
    deletion_password: str | None = None
    posting_claim_token: str | None = None
    media_ids: list[int] = Field(default_factory=list, max_length=20)


class SelfDeleteRequest(BaseModel):
    """тело self-delete без передачи пароля через url"""

    model_config = ConfigDict(extra="forbid")

    deletion_password: str | None = None
