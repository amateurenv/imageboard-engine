"""публичные маршруты для досок"""

from typing import Annotated

from asyncpg import UniqueViolationError
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request

from app.api.dependencies import (
    IpBansRepositoryDependency,
    OptionalCurrentUserDependency,
    PostgresPoolDependency,
    SiteSettingsDependency,
    SpamServiceDependency,
    ThreadsServiceDependency,
    check_ip_bans,
    get_client_ip,
    require_csrf,
)
from app.core.pagination import MAX_PUBLIC_ID, ThreadSort, decode_thread_cursor
from app.repositories.boards import BoardsRepository
from app.schemas.boards import BoardListResponse, BoardSummary
from app.schemas.threads import (
    ThreadCreate,
    ThreadDetail,
    ThreadFeedResponse,
    ThreadListResponse,
    ThreadWithPosts,
)
from app.services.boards import BoardsService
from app.services.media_policy import MediaPolicyError
from app.services.posting_claims import PostingClaimError
from app.services.posting_policy import PostingPermissionError
from app.services.threads import DeletionPasswordError

# все маршруты этого модуля начинаются с /boards
router = APIRouter(
    prefix="/boards",
    tags=["boards"],
)

def get_boards_service(
    postgres_pool: PostgresPoolDependency,
    site_settings: SiteSettingsDependency,
) -> BoardsService:
    """создать service для одного http-запроса"""

    # эти объекты лёгкие и не создают новое подключение к postgresql
    repository = BoardsRepository(postgres_pool)

    return BoardsService(repository, site_settings)

# fastapi вызовет get_boards_service и передаст результат в маршрут
type BoardsServiceDependency = Annotated[
    BoardsService,
    Depends(get_boards_service),
]

@router.get("", response_model=BoardListResponse)
async def list_boards(
    boards_service: BoardsServiceDependency,
) -> BoardListResponse:
    """вернуть список активных досок"""

    return await boards_service.list_public_boards()


@router.get("/{slug}", response_model=BoardSummary)
async def get_board(
    slug: str,
    boards_service: BoardsServiceDependency,
) -> BoardSummary | None:
    """вернуть доску по slug"""

    board = await boards_service.get_public_board(slug)
    if board is None:
        raise HTTPException(status_code=404, detail="board not found")

    return board


@router.get("/{slug}/threads", response_model=ThreadListResponse)
async def list_threads(
    slug: str,
    threads_service: ThreadsServiceDependency,
    limit: int = Query(
        default=30,
        ge=1,
        le=100,
        description="число тредов на странице",
    ),
    cursor: str | None = Query(
        default=None,
        description="cursor из предыдущего ответа",
    ),
) -> ThreadListResponse:
    """страница тредов доски"""

    thread_cursor = decode_thread_cursor(cursor, slug)
    response = await threads_service.list_threads(slug, thread_cursor, limit)
    if response is None:
        raise HTTPException(status_code=404, detail="board not found")

    return response


@router.get("/{slug}/feed", response_model=ThreadFeedResponse)
async def list_board_feed(
    slug: str,
    threads_service: ThreadsServiceDependency,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    cursor: str | None = None,
    sort: ThreadSort = "activity",
) -> ThreadFeedResponse:
    """прочитать ленту обычной доски"""

    scope = f"/{slug}"
    thread_cursor = decode_thread_cursor(cursor, scope, sort)
    response = await threads_service.list_feed(slug, "public", scope, thread_cursor, limit, sort)
    if response is None:
        raise HTTPException(status_code=404, detail="board not found")
    return response


@router.get("/{slug}/threads/{thread_number}", response_model=ThreadDetail)
async def resolve_thread(
    slug: str,
    thread_number: Annotated[int, Path(ge=1, le=MAX_PUBLIC_ID)],
    threads_service: ThreadsServiceDependency,
) -> ThreadDetail:
    """разрешить канонический номер треда обычной доски"""

    thread = await threads_service.resolve_thread(slug, "public", thread_number)
    if thread is None:
        raise HTTPException(status_code=404, detail="thread not found")
    return thread


@router.post("/{slug}/threads", response_model=ThreadWithPosts, status_code=201)
async def create_thread(
    request: Request,
    slug: str,
    thread_create: ThreadCreate,
    threads_service: ThreadsServiceDependency,
    ip_bans_repository: IpBansRepositoryDependency,
    spam_service: SpamServiceDependency,
    current_user: OptionalCurrentUserDependency,
) -> ThreadWithPosts | None:
    """создать тред с первым постом"""

    # забаненные IP не могут создавать треды
    await check_ip_bans(request, ip_bans_repository)
    if current_user is not None and (thread_create.publication_key or thread_create.author_mode):
        await require_csrf(request)

    # rate limit создания тредов на доску
    await spam_service.check_thread_limit(get_client_ip(request), slug)

    try:
        thread = await threads_service.create_thread(slug, thread_create, current_user)
    except UniqueViolationError as exc:
        if exc.constraint_name != "publication_keys_pkey":
            raise
        raise HTTPException(status_code=409, detail={"code": "publication_already_used"}) from exc
    except PostingPermissionError as exc:
        raise HTTPException(
            status_code=exc.http_status,
            detail={"code": exc.code.value, "message": str(exc)},
        ) from exc
    except DeletionPasswordError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": exc.code, "message": "deletion password is required"},
        ) from exc
    except PostingClaimError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"code": exc.code}) from exc
    except MediaPolicyError as exc:
        raise HTTPException(status_code=exc.http_status, detail=exc.to_detail()) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if thread is None:
        raise HTTPException(status_code=404, detail="board not found")

    return thread
