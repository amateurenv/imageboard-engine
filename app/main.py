"""точка входа asgi приложения"""

import asyncio
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from asyncpg import Pool
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.account_feature_privacy import AccountFeaturePrivacyMiddleware
from app.api.admin_ui import router as admin_ui_router
from app.api.maintenance import MaintenanceMiddleware
from app.api.media_delivery import router as media_delivery_router
from app.api.search_privacy import SearchPrivacyMiddleware
from app.api.system import router as system_router
from app.api.v1.auth import handle_error_detail, register
from app.api.v1.router import router as api_v1_router
from app.api.v1.ws import router as ws_router
from app.core.config import get_settings
from app.core.database import close_postgres_pool, create_postgres_pool
from app.core.maintenance import Maintenance
from app.core.redis import close_redis_client, create_redis_client
from app.core.site_settings_repository import load_site_settings
from app.services.media_quota import MediaQuota
from app.services.media_storage import MediaStorage
from app.services.realtime import publish_pending_events
from app.ws.manager import WebSocketManager

# получаем проверенные настройки один раз для всего процесса
settings = get_settings()

@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    """создать подключения при старте и закрыть при остановке"""

    # создаём клиент redis, но соединение откроется при первом запросе
    redis_client = create_redis_client(settings)
    postgres_pool: Pool | None = None

    try:
        # проверяем redis до того, как приложение начнёт принимать запросы
        await redis_client.ping()

        # сохраняем клиент, чтобы маршруты могли его использовать
        application.state.redis_client = redis_client

        # создаём общий пул подключений к postgresql
        postgres_pool = await create_postgres_pool(settings)
        application.state.postgres_pool = postgres_pool

        # загружаем и проверяем настройки сайта из postgresql
        application.state.site_settings = await load_site_settings(
            application.state.postgres_pool
        )
        # upload и worker используют один закрытый корень, который пока не раздаётся наружу
        application.state.media_storage_root = settings.media_storage_root
        storage = MediaStorage(
            settings.media_storage_root, delivery_group_id=settings.media_delivery_group_id
        )
        quota = MediaQuota(postgres_pool, storage, settings)
        application.state.media_quota = quota
        quota.verify_mount()
        maintenance = Maintenance(storage.root)
        application.state.maintenance = maintenance
        spool_probe = storage.prepare_parent(".spool/ready")
        tempfile.tempdir = str(spool_probe.parent)
    except Exception:
        # закрываем уже созданные подключения при неудачном запуске
        if postgres_pool is not None:
            await close_postgres_pool(postgres_pool)
        await close_redis_client(redis_client)
        raise

    manager = WebSocketManager(redis_client, settings.realtime_channel)
    application.state.ws_manager = manager
    # держим очередь в рабочем состоянии и при выключенном публичном маршруте
    realtime_tasks = (
        asyncio.create_task(manager.consume_redis()),
        asyncio.create_task(
            publish_pending_events(
                postgres_pool, redis_client, settings.realtime_channel, maintenance,
            )
        ),
    )

    try:
        # после yield fastapi начинает принимать запросы
        yield
    finally:
        for task in realtime_tasks:
            task.cancel()
        await asyncio.gather(*realtime_tasks, return_exceptions=True)
        # закрываем подключения при штатной остановке или Ctrl+C
        await close_postgres_pool(application.state.postgres_pool)
        await close_redis_client(application.state.redis_client)


# создаём единственный объект fastapi для всего приложения
app = FastAPI(
    # название в интерактивной документации /docs
    title=settings.app_name,

    # подробные ошибки включаются только через APP_DEBUG=true
    debug=settings.app_debug,

    # версия нашего приложения, а не версия fastapi
    version="0.1.0",

    # функция запуска и остановки инфраструктуры
    lifespan=lifespan,
)

app.add_middleware(MaintenanceMiddleware)
app.add_middleware(SearchPrivacyMiddleware)
app.add_middleware(AccountFeaturePrivacyMiddleware)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    """сообщить ошибку поля без пароля, токена и присланного тела"""

    if request.scope.get("endpoint") is register:
        for item in exc.errors():
            if tuple(item["loc"]) == ("body", "handle"):
                length = item["type"] in {"string_too_short", "string_too_long"}
                code = "handle_length" if length else "handle_invalid"
                detail = handle_error_detail(code, request.app.state.site_settings)
                return JSONResponse(status_code=422, content={"detail": detail})

    details = [
        {"loc": item["loc"], "msg": item["msg"], "type": item["type"]}
        for item in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": details})


# подключаем служебные маршруты без версии
app.include_router(system_router)
# локальная админ-страница использует те же защищённые api-маршруты
app.include_router(admin_ui_router)
# этот маршрут возвращает только X-Accel-Redirect, байты отдаёт internal nginx
app.include_router(media_delivery_router)

# подключаем первую версию публичного API
app.include_router(api_v1_router)
if settings.realtime_enabled:
    app.include_router(ws_router, prefix=api_v1_router.prefix)
