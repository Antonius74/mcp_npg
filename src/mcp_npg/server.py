"""Nexi NPG/XPay-only MCP server."""

from mcp.server.fastmcp import FastMCP

from .npg_gateway import register_npg_gateway_tools


def build_server() -> FastMCP:
    server = FastMCP("npg-gateway")
    register_npg_gateway_tools(server)
    return server
