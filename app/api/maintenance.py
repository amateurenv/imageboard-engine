"""ограничить изменяющие http-запросы при резервном копировании"""

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send


class MaintenanceMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] in {"GET", "HEAD", "OPTIONS"}:
            await self.app(scope, receive, send)
            return

        # удерживаем допуск до завершения маршрута и освобождения тела запроса
        with scope["app"].state.maintenance.write() as allowed:
            if allowed:
                await self.app(scope, receive, send)
            else:
                response = JSONResponse(
                    {"detail": {
                        "code": "maintenance_read_only",
                        "message": "Выполняется резервное копирование. Попробуйте позже",
                    }},
                    status_code=503,
                    headers={"Cache-Control": "no-store"},
                )
                await response(scope, receive, send)
