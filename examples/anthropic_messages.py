"""Anthropic remote MCP example restricted to read-only gateway tools."""

import os

import anthropic

client = anthropic.Anthropic()
response = client.beta.messages.create(
    model=os.environ["ANTHROPIC_MODEL"],
    max_tokens=1200,
    betas=["mcp-client-2025-11-20"],
    mcp_servers=[{
        "type": "url",
        "url": os.environ["NPG_MCP_URL"],
        "name": "npg_mcp",
        "authorization_token": os.environ["NPG_MCP_AUTH_TOKEN"],
    }],
    tools=[{
        "type": "mcp_toolset",
        "mcp_server_name": "npg_mcp",
        "default_config": {"enabled": False},
        "configs": {
            "npg_get_order": {"enabled": True},
            "npg_get_operation": {"enabled": True},
            "npg_list_payment_methods": {"enabled": True},
            "npg_get_paybylink": {"enabled": True},
        },
    }],
    messages=[{
        "role": "user",
        "content": "Read Nexi test order ORDER1001 and summarize its status.",
    }],
)

for block in response.content:
    if getattr(block, "text", None):
        print(block.text)
