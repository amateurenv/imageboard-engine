"""правила работы с тредами и постами"""

# ruff: noqa: E501 - policy claim передаёт все поля без скрытых промежуточных объектов

from uuid import UUID

from app.core.pagination import (
    BacklinkCursor,
    PostCursor,
    ThreadCursor,
    ThreadSort,
    encode_backlink_cursor,
    encode_post_cursor,
    encode_thread_cursor,
)
from app.core.post_markup import automatic_subject, reference_ids
from app.core.security import hash_password, hash_token
from app.core.site_settings import SiteSettings
from app.core.urls import thread_canonical_url
from app.repositories.threads import (
    PostCreationResult,
    PostRecord,
    Publication,
    PublicMediaRecord,
    ThreadPagePosition,
    ThreadRecord,
    ThreadsRepository,
)
from app.repositories.users import UserRecord
from app.schemas.media import PublicMediaUrls
from app.schemas.threads import (
    BACKLINK_PAGE_LIMIT,
    BacklinkBatchPage,
    BacklinkBatchRequest,
    BacklinkBatchResponse,
    PostBacklinksResponse,
    PostCreate,
    PostRead,
    PostSummary,
    PublicationReceipt,
    PublicPost,
    ThreadCreate,
    ThreadDetail,
    ThreadFeedResponse,
    ThreadListResponse,
    ThreadPageResponse,
    ThreadPreview,
    ThreadSummary,
    ThreadWithPosts,
)
from app.services.posting_claims import PostingClaimError, PostingClaimsService
from app.services.posting_policy import PostingBoard, check_posting_permission


class DeletionPasswordError(ValueError):
    """пароль self-delete отсутствует или не подходит для bcrypt"""

    code = "deletion_password_required"


class ThreadsService:
    """подготовка данных тредов и постов для публичного api"""

    def __init__(
        self,
        repository: ThreadsRepository,
        site_settings: SiteSettings,
        posting_claims: PostingClaimsService | None = None,
    ) -> None:
        # сервис получает репозиторий и настройки сайта
        self._repository = repository
        self._site_settings = site_settings
        self._posting_claims = posting_claims

    async def list_threads(
        self, board_slug: str, cursor: ThreadCursor | None, limit: int
    ) -> ThreadListResponse | None:
        """вернуть компактную страницу тредов существующего api"""

        records = await self._repository.list_thread_summaries(
            board_slug, self._cursor_position(cursor), limit
        )
        if records is None:
            return None
        next_cursor = None
        if len(records) > limit:
            last = records[limit - 1]
            next_cursor = encode_thread_cursor(
                board_slug=board_slug, sticky=last.is_sticky,
                bumped_at=last.bumped_at, thread_id=last.id,
            )
        return ThreadListResponse(
            items=[
                ThreadSummary(
                    id=record.id, subject=record.subject, is_sticky=record.is_sticky,
                    bumped_at=record.bumped_at, canonical_url=self._thread_url(record),
                )
                for record in records[:limit]
            ],
            next_cursor=next_cursor,
        )

    async def list_feed(
        self,
        board_slug: str,
        board_type: str,
        cursor_scope: str,
        cursor: ThreadCursor | None,
        limit: int,
        sort: ThreadSort,
    ) -> ThreadFeedResponse | None:
        """вернуть страницу ленты с постами и счётчиками"""

        page = await self._repository.list_threads_page(
            slug=board_slug,
            board_type=board_type,
            position=self._cursor_position(cursor),
            limit=limit,
            sort=sort,
        )
        if page is None:
            return None
        records, has_more = page
        next_cursor = None
        if has_more:
            last = records[-1]
            next_cursor = encode_thread_cursor(
                board_slug=cursor_scope,
                sticky=last.thread.is_sticky,
                bumped_at=last.thread.created_at if sort == "created" else last.thread.bumped_at,
                thread_id=last.thread.id,
                sort=sort,
                reply_count=last.reply_count if sort == "replies" else None,
            )

        items = []
        for record in records:
            detail = self._to_detail(record.thread)
            items.append(
                ThreadPreview(
                    **detail.model_dump(),
                    op=None if record.op is None else self._to_post_read(
                        record.op, detail.canonical_url
                    ),
                    replies=[
                        self._to_post_read(post, detail.canonical_url) for post in record.replies
                    ],
                    reply_count=record.reply_count,
                )
            )
        return ThreadFeedResponse(items=items, next_cursor=next_cursor)

    @staticmethod
    def _cursor_position(cursor: ThreadCursor | None) -> ThreadPagePosition | None:
        """преобразовать cursor в ключ запроса postgresql"""

        if cursor is None:
            return None
        key = cursor.bumped_at if cursor.reply_count is None else cursor.reply_count
        return ThreadPagePosition(cursor.sticky, key, cursor.id)

    async def resolve_thread(
        self, slug: str, board_type: str, thread_number: int
    ) -> ThreadDetail | None:
        """разрешить адрес треда для перехода на числовой rest маршрут"""

        thread = await self._repository.resolve_thread(slug, board_type, thread_number)
        return None if thread is None else self._to_detail(thread)

    async def get_post(self, post_id: int) -> PublicPost | None:
        """прочитать отдельный пост для карточки или перехода"""

        record = await self._repository.get_public_post(post_id)
        if record is None:
            return None
        url = thread_canonical_url(record.board_type, record.board_slug, record.thread_number)
        post = self._to_post_read(record.post, url)
        return PublicPost(**post.model_dump(), is_op=record.is_op)

    async def list_backlinks(
        self, post_id: int, cursor: BacklinkCursor | None, limit: int
    ) -> PostBacklinksResponse | None:
        """вернуть страницу обратных ссылок после cursor"""

        ids = await self._repository.list_backlinks_page(
            post_id, None if cursor is None else cursor.after_id, limit
        )
        if ids is None:
            return None
        return PostBacklinksResponse(
            items=ids[:limit],
            next_cursor=(
                encode_backlink_cursor(post_id=post_id, after_id=ids[limit - 1])
                if len(ids) > limit else None
            ),
        )

    async def list_backlinks_batch(self, batch: BacklinkBatchRequest) -> BacklinkBatchResponse:
        rows = await self._repository.list_backlinks_batch(
            [target.post_id for target in batch.targets],
            [target.after_id for target in batch.targets],
            BACKLINK_PAGE_LIMIT,
        )
        return BacklinkBatchResponse(targets=[
            BacklinkBatchPage(
                post_id=target.post_id,
                available=available,
                items=ids[:BACKLINK_PAGE_LIMIT],
                next_after_id=ids[:BACKLINK_PAGE_LIMIT][-1] if ids else target.after_id,
                has_more=len(ids) > BACKLINK_PAGE_LIMIT,
            )
            for target, (available, ids) in zip(batch.targets, rows, strict=True)
        ])

    async def get_thread(
        self,
        thread_id: int,
        cursor: PostCursor | None,
        limit: int,
    ) -> ThreadPageResponse | None:
        """вернуть OP и страницу последних или более старых ответов"""

        page = await self._repository.get_thread_page(
            thread_id=thread_id,
            before_id=None if cursor is None else cursor.before_id,
            limit=limit,
        )
        if page is None:
            return None

        reply_records = page.replies[:limit]
        next_cursor = None
        if len(page.replies) > limit and reply_records:
            next_cursor = encode_post_cursor(
                thread_id=thread_id,
                before_id=reply_records[-1].id,
            )

        # база вернула ответы от новых к старым, интерфейс получает привычный порядок
        replies = [
            self._to_post_read(post, self._thread_url(page.thread))
            for post in reversed(reply_records)
        ]

        return ThreadPageResponse(
            thread=self._to_detail(page.thread),
            op=(
                None
                if page.op is None
                else self._to_post_read(page.op, self._thread_url(page.thread))
            ),
            replies=replies,
            next_cursor=next_cursor,
        )

    async def create_thread(
        self, board_slug: str, thread_create: ThreadCreate, actor: UserRecord | None = None
    ) -> ThreadWithPosts | None:
        """создать тред с первым постом и проверкой настроек"""

        board = await self._repository.get_board_posting(board_slug)
        if board is None:
            return None

        check_posting_permission(
            PostingBoard(
                board.board_type, board.owner_user_id,
                board.thread_creation_policy, board.reply_policy,
            ),
            policy=board.thread_creation_policy,
            actor_user_id=None if actor is None else actor.id,
            actor_role=None if actor is None else actor.role,
        )

        subject = thread_create.subject.strip() or automatic_subject(
            thread_create.body, self._site_settings.thread.max_subject_length
        )
        self._check_subject_length(subject)
        self._check_post_length(thread_create.body)
        author_name, publication = await self._publication(thread_create, actor)
        references = reference_ids(thread_create.body)
        deletion_password_hash = self._deletion_password_hash(
            actor, thread_create.deletion_password
        )

        if thread_create.media_ids:
            if self._posting_claims is None or thread_create.posting_claim_token is None:
                raise PostingClaimError("posting_claim_required")
            claim_board = await self._posting_claims._claims.get_board(board_slug)
            if claim_board is None:
                return None
            check_posting_permission(
                PostingBoard(claim_board.board_type, claim_board.owner_user_id, claim_board.thread_creation_policy, claim_board.reply_policy),
                policy=claim_board.thread_creation_policy, actor_user_id=None if actor is None else actor.id,
                actor_role=None if actor is None else actor.role,
            )
            creation_result = await self._posting_claims.create_thread_with_media(
                claim_board, actor, subject, author_name,
                thread_create.body, deletion_password_hash, thread_create.posting_claim_token,
                thread_create.media_ids, publication=publication, references=references,
            )
        else:
            creation_result = await self._repository.create_thread(
            board_id=board.id,
            subject=subject,
            author_name=author_name,
            body=thread_create.body,
            author_user_id=None if actor is None else actor.id,
            deletion_password_hash=deletion_password_hash,
            publication=publication,
            reference_ids=references,
            )

        media_by_post = (
            await self._repository.get_public_media_for_posts([creation_result.post.id])
            if thread_create.media_ids
            else {}
        )
        canonical_url = thread_canonical_url(
            board.board_type, board_slug, creation_result.thread.thread_number
        )
        return ThreadWithPosts(
            thread=self._to_detail(creation_result.thread).model_copy(
                update={"canonical_url": canonical_url}
            ),
            posts=[
                self._to_post_summary(
                    creation_result.post,
                    canonical_url,
                    media_by_post.get(creation_result.post.id, ()),
                )
            ],
        )

    async def create_post(
        self, thread_id: int, post_create: PostCreate, actor: UserRecord | None = None
    ) -> PostSummary | None:
        """создать пост в треде: вставка, бамп треда, ссылки >>N"""

        board = await self._repository.get_thread_posting(thread_id)
        if board is None:
            return None
        thread = await self._repository.get_thread(thread_id)
        if thread is None:
            return None
        check_posting_permission(
            PostingBoard(
                board.board_type, board.owner_user_id,
                board.thread_creation_policy, board.reply_policy,
            ),
            policy=board.reply_policy,
            actor_user_id=None if actor is None else actor.id,
            actor_role=None if actor is None else actor.role,
        )
        self._check_post_length(post_create.body)
        author_name, publication = await self._publication(post_create, actor)
        deletion_password_hash = self._deletion_password_hash(actor, post_create.deletion_password)

        references = reference_ids(post_create.body)
        creation_result: PostCreationResult | None

        if post_create.media_ids:
            if self._posting_claims is None or post_create.posting_claim_token is None:
                raise PostingClaimError("posting_claim_required")
            claim_board = await self._posting_claims._claims.get_board_by_thread(thread_id)
            if claim_board is None:
                return None
            check_posting_permission(
                PostingBoard(claim_board.board_type, claim_board.owner_user_id, claim_board.thread_creation_policy, claim_board.reply_policy),
                policy=claim_board.reply_policy, actor_user_id=None if actor is None else actor.id,
                actor_role=None if actor is None else actor.role,
            )
            creation_result = await self._posting_claims.create_post_with_media(
                claim_board, thread_id, actor, author_name, post_create.body,
                references, deletion_password_hash, post_create.posting_claim_token,
                post_create.media_ids, publication=publication,
            )
        else:
            creation_result = await self._repository.create_post(
            thread_id=thread_id,
            author_name=author_name,
            body=post_create.body,
            reference_ids=references,
            author_user_id=None if actor is None else actor.id,
            deletion_password_hash=deletion_password_hash,
            publication=publication,
            )
        if creation_result is None:
            return None

        # транслируем realtime-событие только после успешного коммита поста
        media_by_post = (
            await self._repository.get_public_media_for_posts([creation_result.post.id])
            if post_create.media_ids
            else {}
        )
        return self._to_post_summary(
            creation_result.post,
            thread_url=self._thread_url(thread),
            media=media_by_post.get(creation_result.post.id, ()),
        )

    def _check_subject_length(self, subject: str) -> None:
        """проверить длину заголовка по thread.max_subject_length"""

        max_length = self._site_settings.thread.max_subject_length
        if len(subject) > max_length:
            raise ValueError(f"subject too long: {len(subject)} > {max_length}")

    def _check_post_length(self, body: str) -> None:
        """проверить длину поста по post.max_post_length"""

        max_length = self._site_settings.post.max_post_length
        if len(body) > max_length:
            raise ValueError(f"body too long: {len(body)} > {max_length}")

    async def _publication(
        self, draft: ThreadCreate | PostCreate, actor: UserRecord | None
    ) -> tuple[str | None, Publication]:
        """разрешить имя только из собственной profile-доски"""

        # cookie могла измениться в другой вкладке после открытия формы
        if ("expected_actor_id" in draft.model_fields_set
            and draft.expected_actor_id != (actor.id if actor else None)):
            raise PostingClaimError("publication_session_changed", 403)
        key = hash_token(str(draft.publication_key)) if draft.publication_key else None
        if draft.author_mode != "profile":
            return None, Publication(key_hash=key)
        profile = await self._repository.get_profile_author(actor.id) if actor else None
        if profile is None:
            raise PostingClaimError("public_profile_required", 403)
        handle, name = profile
        return name, Publication(handle, key)

    async def get_publication(
        self, key: UUID, actor: UserRecord | None
    ) -> PublicationReceipt | None:
        """подтвердить запись по ключу и действующей сессии отправителя"""

        row = await self._repository.get_publication(
            hash_token(str(key)), None if actor is None else actor.id,
        )
        if row is None:
            return None
        return PublicationReceipt(
            post_id=row["id"], thread_id=row["thread_id"], is_op=row["is_op"],
            thread_canonical_url=thread_canonical_url(
                row["board_type"], row["slug"], row["thread_number"]
            ),
        )

    @staticmethod
    def _deletion_password_hash(actor: UserRecord | None, password: str | None) -> str | None:
        """создать отдельный bcrypt hash только для анонимной публикации"""

        if actor is not None:
            return None
        if password is None or not password or len(password.encode("utf-8")) > 72:
            raise DeletionPasswordError("deletion password is required")
        return hash_password(password)

    def _to_detail(self, thread: ThreadRecord) -> ThreadDetail:
        """запись репозитория в схему подробного ответа"""

        return ThreadDetail(
            id=thread.id,
            subject=thread.subject,
            is_sticky=thread.is_sticky,
            is_locked=thread.is_locked,
            is_archived=thread.is_archived,
            created_at=thread.created_at,
            bumped_at=thread.bumped_at,
            canonical_url=self._thread_url(thread),
        )

    def _to_post_summary(
        self,
        post: PostRecord,
        thread_url: str = "",
        media: tuple[PublicMediaRecord, ...] | None = None,
    ) -> PostSummary:
        """данные поста с именем по умолчанию из настроек локализации"""

        return PostSummary(
            id=post.id,
            author_name=post.author_name or self._site_settings.localization.anonymous_name,
            body=post.body,
            created_at=post.created_at,
            thread_canonical_url=thread_url,
            media=[
                PublicMediaUrls(
                    media_kind=item.media_kind,
                    preview_url=(
                        f"/media/{item.public_key}/preview"
                        if item.media_kind in {"image", "video", "video_note"}
                        or (item.media_kind == "sticker" and item.is_animation)
                        else None
                    ),
                    display_url=(
                        f"/media/{item.public_key}/display"
                        if item.media_kind == "image"
                        or (item.media_kind == "sticker" and not item.is_animation)
                        else None
                    ),
                    content_url=(
                        f"/media/{item.public_key}/content"
                        if item.media_kind in {"audio", "voice", "video", "video_note"}
                        or (item.media_kind == "sticker" and item.is_animation)
                        else None
                    ),
                    mime_type=item.canonical_mime_type or "image/webp",
                    is_animation=item.is_animation,
                    duration_seconds=item.duration_seconds,
                )
                for item in (post.media if media is None else media)
            ],
        )

    def _to_post_read(self, post: PostRecord, thread_url: str) -> PostRead:
        """добавить видимые связи к публичному посту"""

        return PostRead(
            **self._to_post_summary(post, thread_url).model_dump(),
            reference_ids=list(post.reference_ids),
            backlink_ids=list(post.backlink_ids),
            backlink_count=post.backlink_count,
            author_profile_url=f"/@{post.public_author_handle}" if post.public_author_handle else None,
            next_backlink_cursor=(
                encode_backlink_cursor(post_id=post.id, after_id=post.backlink_ids[-1])
                if post.backlink_count > len(post.backlink_ids) else None
            ),
        )

    @staticmethod
    def _thread_url(thread: ThreadRecord) -> str:
        """не подставлять технический id в публичную ссылку"""

        if not thread.board_slug or not thread.thread_number:
            return ""
        return thread_canonical_url(thread.board_type, thread.board_slug, thread.thread_number)
