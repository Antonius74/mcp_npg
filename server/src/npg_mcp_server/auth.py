"""Bearer-token gate for the merchant MCP endpoint."""

from __future__ import annotations

import secrets
from contextvars import ContextVar
from dataclasses import dataclass

from starlette.responses import JSONResponse


@dataclass(frozen=True)
class GatewayCredentials:
    api_key: str = ""
    terminal: str = ""
    alias: str = ""
    legacy_mac_key: str = ""


_gateway_credentials: ContextVar[GatewayCredentials] = ContextVar(
    "npg_gateway_credentials", default=GatewayCredentials()
)


def current_gateway_credentials() -> GatewayCredentials:
    return _gateway_credentials.get()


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

        headers = {key.lower(): value.decode("latin-1") for key, value in scope.get("headers", [])}
        authorization = headers.get(b"authorization", "")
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

        token = _gateway_credentials.set(GatewayCredentials(
            api_key=headers.get(b"x-npg-api-key", "").strip(),
            terminal=headers.get(b"x-npg-terminal", "").strip(),
            alias=headers.get(b"x-npg-alias", "").strip(),
            legacy_mac_key=headers.get(b"x-npg-legacy-mac-key", "").strip(),
        ))
        try:
            await self.app(scope, receive, send)
        finally:
            _gateway_credentials.reset(token)
