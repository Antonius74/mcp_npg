"""Shared credential and MCP helpers for the provider examples."""
import asyncio
import getpass
import json
import os
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mcp_runtime import NEVER_EXPOSE_TO_LLM, ClientCredentials, call_mcp_tool, list_mcp_tools, result_text


def credentials():
    return ClientCredentials(
        mcp_url=os.getenv("NPG_MCP_URL", "http://127.0.0.1:8082/mcp"),
        mcp_auth_token=getpass.getpass("MCP service bearer token: "),
        gateway_api_key=getpass.getpass("Nexi gateway API key: "),
        environment=input("Gateway environment [test/production] (test): ").strip() or "test",
        terminal=getpass.getpass("Legacy terminal (blank if unused): "),
        alias=getpass.getpass("Legacy alias (blank if unused): "),
        legacy_mac_key=getpass.getpass("Legacy MAC key (blank if unused): "),
    )


def catalog(creds):
    return asyncio.run(list_mcp_tools(creds)).tools


def schemas(tools):
    return [
        {"type": "function", "function": {
            "name": item.name,
            "description": item.description or "NPG gateway operation",
            "parameters": item.inputSchema,
        }}
        for item in tools if item.name not in NEVER_EXPOSE_TO_LLM
    ]


def execute(creds, name, arguments):
    if name in NEVER_EXPOSE_TO_LLM:
        return "Tool not available to LLM clients."
    if name not in {"npg_get_order", "npg_get_operation", "npg_list_payment_methods", "npg_get_paybylink"}:
        print(f"\nProposed gateway action: {name}\n{json.dumps(arguments, indent=2)}")
        phrase = "APPROVE PRODUCTION" if creds.environment == "production" else "APPROVE TEST"
        if input(f"Type {phrase} to execute these exact arguments: ").strip() != phrase:
            return "Merchant operator declined this action."
    result = asyncio.run(call_mcp_tool(creds, name, arguments))
    return result_text(result, creds)
