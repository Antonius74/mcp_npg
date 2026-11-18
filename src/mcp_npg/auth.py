"""Bearer-token gate for the merchant MCP endpoint."""

from __future__ import annotations

import secrets

from starlette.responses import JSONResponse


class MerchantAuthMiddleware:
    def __init__(self, app, token: str):
        if not token:
            raise RuntimeError("NPG_MCP_AUTH_TOKEN must be configured")
        self.app = app
        self._token = token

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        if scope.get("path") == "/healthz":
            await self.app(scope, receive, send)
            return

        authorization = next(
            (value for key, value in scope.get("headers", []) if key == b"authorization"),
            b"",
        ).decode("latin-1")
        scheme, _, credential = authorization.partition(" ")
        if scheme.lower() != "bearer" or not secrets.compare_digest(
            credential.strip(), self._token
        ):
            response = JSONResponse(
                {"error": "unauthorized"},
                status_code=401,
                headers={"WWW-Authenticate": 'Bearer realm="npg-mcp"'},
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)
