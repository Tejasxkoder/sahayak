"""Cross-origin access for the public API, decided per key instead of per server.

The console's CORS list is fixed. A store's pages are not: each publishable key names its own.
So for ``/api/v1/public`` this answers the browser's preflight itself, and lets the route say,
through ``request.state.cors_origin``, which page may read its answer.
"""

from __future__ import annotations

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

PREFIX = "/api/v1/public"
ALLOW_METHODS = "GET, POST, OPTIONS"
ALLOW_HEADERS = "Content-Type, Authorization, X-Sahayak-Key, X-Request-ID"
EXPOSE_HEADERS = "X-Request-ID, Retry-After"
PREFLIGHT_MAX_AGE = "600"


class PublicCORSMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith(PREFIX):
            await self.app(scope, receive, send)
            return

        origin = Headers(scope=scope).get("origin")
        if origin and scope["method"] == "OPTIONS":
            # A preflight carries no key, so it cannot be judged here. It only lets the browser
            # send the real request, which the route then accepts or refuses.
            response = Response(
                status_code=204,
                headers={
                    "Access-Control-Allow-Origin": origin,
                    "Access-Control-Allow-Methods": ALLOW_METHODS,
                    "Access-Control-Allow-Headers": ALLOW_HEADERS,
                    "Access-Control-Max-Age": PREFLIGHT_MAX_AGE,
                    "Vary": "Origin",
                },
            )
            await response(scope, receive, send)
            return

        async def send_with_origin(message: Message) -> None:
            if message["type"] == "http.response.start":
                allowed = scope.get("state", {}).get("cors_origin")
                if allowed:
                    headers = MutableHeaders(scope=message)
                    headers["Access-Control-Allow-Origin"] = allowed
                    headers["Access-Control-Expose-Headers"] = EXPOSE_HEADERS
                    headers.append("Vary", "Origin")
            await send(message)

        await self.app(scope, receive, send_with_origin)
