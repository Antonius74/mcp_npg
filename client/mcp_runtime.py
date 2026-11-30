"""Client-side MCP transport and credential injection helpers.

Gateway keys are provided by the merchant application at runtime, sent only in
HTTP headers, and never added to model messages or MCP tool arguments.
"""

from __future__ import annotations

import re
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx
from mcp import ClientSession

try:
    from mcp.client.streamable_http import streamable_http_client
    _NEW_STREAMABLE_HTTP_API = True
except ImportError:  # Compatibility with MCP SDK releases before the rename.
    from mcp.client.streamable_http import streamablehttp_client

    _NEW_STREAMABLE_HTTP_API = False


@asynccontextmanager
async def _streamable_client(
    url: str,
    headers: dict[str, str],
    httpx_client_factory=None,
    terminate_on_close: bool = True,
):
    """Use the MCP SDK's current or legacy Streamable HTTP client signature."""
    if _NEW_STREAMABLE_HTTP_API:
        timeout = httpx.Timeout(30, read=300)
        factory = httpx_client_factory or httpx.AsyncClient
        async with factory(headers=headers, timeout=timeout) as http_client:
            async with streamable_http_client(
                url, http_client=http_client, terminate_on_close=terminate_on_close
            ) as streams:
                yield streams
        return

    kwargs = {"headers": headers}
    if httpx_client_factory:
        kwargs["httpx_client_factory"] = httpx_client_factory
    async with streamablehttp_client(
        url, terminate_on_close=terminate_on_close, **kwargs
    ) as streams:
        yield streams


@dataclass
class ClientCredentials:
    mcp_url: str
    gateway_api_key: str
    mcp_auth_token: str = ""
    environment: str = "test"
    terminal: str = ""
    alias: str = ""
    legacy_mac_key: str = ""

    def __post_init__(self) -> None:
        self.gateway_api_key = normalize_gateway_api_key(self.gateway_api_key)
        self.mcp_auth_token = normalize_mcp_auth_token(self.mcp_auth_token)
        self.terminal = _clean_header_value(self.terminal, "Terminal")
        self.alias = _clean_header_value(self.alias, "Alias")
        self.legacy_mac_key = _clean_header_value(self.legacy_mac_key, "Chiave MAC")

    def headers(self) -> dict[str, str]:
        headers = {"X-NPG-API-Key": self.gateway_api_key}
        if self.mcp_auth_token:
            headers["Authorization"] = f"Bearer {self.mcp_auth_token}"
        if self.terminal:
            headers["X-NPG-Terminal"] = self.terminal
        if self.alias:
            headers["X-NPG-Alias"] = self.alias
        if self.legacy_mac_key:
            headers["X-NPG-Legacy-MAC-Key"] = self.legacy_mac_key
        return headers


def normalize_gateway_api_key(value: str) -> str:
    """Remove copied environment labels and whitespace before putting a key in a header."""
    key = str(value).strip()
    key = re.sub(
        r"^(?:STG|STAGING|TEST|SANDBOX|PROD|PRODUCTION|X-API-KEY)\s*:\s*",
        "",
        key,
        flags=re.IGNORECASE,
    ).strip()
    if not key and not str(value).strip():
        return ""
    if not key:
        raise ValueError("Inserisci la X-Api-Key Nexi senza prefissi vuoti come ‘STG:’.")
    return _clean_header_value(key, "X-Api-Key")


def normalize_mcp_auth_token(value: str) -> str:
    """Normalize a copied Bearer token and reject values unsafe for HTTP headers."""
    token = str(value).strip()
    token = re.sub(r"^Bearer\s+", "", token, flags=re.IGNORECASE).strip()
    if not token and str(value).strip():
        raise ValueError("Inserisci il token MCP senza il prefisso vuoto ‘Bearer’.")
    return _clean_header_value(token, "Token Bearer MCP")


def _clean_header_value(value: str, label: str) -> str:
    value = str(value).strip()
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in value):
        raise ValueError(
            f"{label}: valore non valido per un header HTTP. Rimuovi ritorni a capo e caratteri di controllo."
        )
    return value


READ_ONLY_TOOLS = {
    "npg_get_order",
    "npg_get_operation",
    "npg_list_payment_methods",
    "npg_get_paybylink",
}

NEVER_EXPOSE_TO_LLM = {
    "npg_s2s_init",
    "npg_s2s_pay",
    "npg_ap2_s2s_init",
    "npg_ap2_s2s_pay",
    "npg_legacy_contract_payment",
}


def is_read_only(name: str, arguments: dict[str, Any]) -> bool:
    if name in READ_ONLY_TOOLS:
        return True
    return name == "npg_rest_call" and str(arguments.get("method", "")).upper() == "GET"


def set_environment(arguments: dict[str, Any], environment: str) -> dict[str, Any]:
    result = dict(arguments)
    if "environment" in result:
        result["environment"] = environment
    return result


async def list_mcp_tools(credentials: ClientCredentials):
    """Discover tool schemas without requiring a gateway API key."""
    headers = {}
    if credentials.mcp_auth_token:
        headers["Authorization"] = f"Bearer {credentials.mcp_auth_token}"
    async with _streamable_client(credentials.mcp_url, headers) as (
        read,
        write,
        _,
    ):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return await session.list_tools()


async def call_mcp_tool(
    credentials: ClientCredentials,
    name: str,
    arguments: dict[str, Any],
) -> Any:
    """Call one tool with client-held credentials injected as HTTP headers."""
    async with _streamable_client(credentials.mcp_url, credentials.headers()) as (
        read,
        write,
        _,
    ):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return await session.call_tool(
                name,
                set_environment(arguments, credentials.environment),
            )


def result_text(result: Any, credentials: ClientCredentials | None = None) -> str:
    """Extract text and remove client-held secrets before it reaches an LLM."""
    text = "\n".join(
        item.text for item in result.content if getattr(item, "text", None)
    )
    if credentials:
        for secret in (
            credentials.gateway_api_key,
            credentials.mcp_auth_token,
            credentials.terminal,
            credentials.alias,
            credentials.legacy_mac_key,
        ):
            if secret:
                text = text.replace(secret, "[REDACTED]")
    return text
