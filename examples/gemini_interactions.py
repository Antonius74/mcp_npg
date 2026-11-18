"""Gemini remote MCP example restricted to read-only gateway tools."""

import os

from google import genai

client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
interaction = client.interactions.create(
    model=os.environ["GEMINI_MODEL"],
    input="Read Nexi test order ORDER1001 and summarize its current state.",
    tools=[{
        "type": "mcp_server",
        "name": "npg_mcp",
        "url": os.environ["NPG_MCP_URL"],
        "headers": {"Authorization": f"Bearer {os.environ['NPG_MCP_AUTH_TOKEN']}"},
        "allowed_tools": [
            "npg_get_order", "npg_get_operation",
            "npg_list_payment_methods", "npg_get_paybylink",
        ],
    }],
)

print(interaction)
