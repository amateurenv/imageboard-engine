"""сокрыть поисковые параметры от access-лога asgi сервера"""

from starlette.types import ASGIApp, Message, Receive, Scope, Send


class SearchPrivacyMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] not in {"/api/v1/search", "/api/v1/search/"}:
            await self.app(scope, receive, send)
            return
        # серверу оставляем копию без query string, маршруту — исходные параметры
        app_scope = dict(scope)
        scope["query_string"] = b""
        async def send_private(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = [(key, value) for key, value in message.get("headers", [])
                           if key.lower() != b"cache-control"]
                headers.append((b"cache-control", b"no-store"))
                message["headers"] = headers
            await send(message)

        await self.app(app_scope, receive, send_private)
