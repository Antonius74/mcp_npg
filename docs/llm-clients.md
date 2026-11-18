# Connect LLM clients to mcp_npg

The MCP endpoint uses Streamable HTTP at `NPG_MCP_URL`, with `Authorization: Bearer <NPG_MCP_AUTH_TOKEN>`. The Nexi API key is never sent by the client: it stays in the MCP server environment.

The examples use the safe read tools for Gemini and Anthropic because their direct MCP connectors do not expose a per-tool-call approval response flow. For production writes on any provider, use an application-controlled MCP client and show the exact tool plus arguments to a merchant approver before calling `session.call_tool`. OpenAI's example uses its built-in `require_approval="always"`. The Ollama example includes a local test-only confirmation loop.

Set these values in the merchant application environment:

```bash
export NPG_MCP_URL="https://mcp.merchant.example/mcp"
export NPG_MCP_AUTH_TOKEN="<merchant-issued-token>"
export NPG_RETURN_URL="https://merchant.example/npg/return"
export NPG_CANCEL_URL="https://merchant.example/npg/cancel"
export NPG_NOTIFICATION_URL="https://merchant.example/npg/notify"
```

Do not hard-code the bearer token in source, send it in prompts, or use the Nexi API key as the MCP token.

## OpenAI Responses API

Install `openai` with `pip install openai` and set `OPENAI_API_KEY` plus `OPENAI_MODEL`. This example connects to the remote MCP server, restricts the tool list, and asks for approval before every tool call. The sample request uses the Nexi test environment. Review the approval request arguments before approving.

```python
import json
import os

from openai import OpenAI

client = OpenAI()
model = os.environ["OPENAI_MODEL"]
tools = [{
    "type": "mcp",
    "server_label": "npg_mcp",
    "server_description": "Merchant Nexi NPG test gateway tools",
    "server_url": os.environ["NPG_MCP_URL"],
    "headers": {"Authorization": f"Bearer {os.environ['NPG_MCP_AUTH_TOKEN']}"},
    "allowed_tools": [
        "npg_get_order",
        "npg_get_operation",
        "npg_list_payment_methods",
        "npg_get_paybylink",
        "npg_rest_call",
        "npg_create_hpp_order",
        "npg_create_paybylink",
        "npg_create_build_order",
        "npg_legacy_simple_payment",
        "npg_legacy_backoffice",
        "npg_legacy_notification_mac",
    ],
    "require_approval": "always",
}]

response = client.responses.create(
    model=model,
    input=(
        "Prepare a TEST hosted payment page for order ORDER1002, EUR 10.00. "
        f"Return URL: {os.environ['NPG_RETURN_URL']}. "
        f"Cancel URL: {os.environ['NPG_CANCEL_URL']}. "
        f"Notification URL: {os.environ['NPG_NOTIFICATION_URL']}."
    ),
    tools=tools,
)

while True:
    request = next(
        (item for item in response.output if item.type == "mcp_approval_request"),
        None,
    )
    if request is None:
        break

    print("Requested MCP tool:", request.name)
    print("Arguments:", request.arguments)
    answer = input("Approve this exact TEST action? Type yes to continue: ").strip().lower()
    response = client.responses.create(
        model=model,
        tools=tools,
        previous_response_id=response.id,
        input=[{
            "type": "mcp_approval_response",
            "approve": answer == "yes",
            "approval_request_id": request.id,
        }],
    )

print(response.output_text)
```

The Responses API sends an `mcp_approval_request` output item when a call needs approval; the application answers it with an `mcp_approval_response`. See [OpenAI MCP server documentation](https://developers.openai.com/api/docs/guides/tools-connectors-mcp).

## Gemini Interactions API

Install `google-genai` with `pip install google-genai`, set `GEMINI_API_KEY` and `GEMINI_MODEL`. The Interactions API can connect directly to remote Streamable HTTP MCP servers. This example allowlists only read-only calls, because the direct connector does not have an equivalent per-action approval field.

```python
import os

from google import genai

client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
interaction = client.interactions.create(
    model=os.environ["GEMINI_MODEL"],
    input="Read the Nexi test order ORDER1001 and summarize its current state.",
    tools=[{
        "type": "mcp_server",
        "name": "npg_mcp",
        "url": os.environ["NPG_MCP_URL"],
        "headers": {
            "Authorization": f"Bearer {os.environ['NPG_MCP_AUTH_TOKEN']}"
        },
        "allowed_tools": ["npg_get_order", "npg_get_operation", "npg_list_payment_methods", "npg_get_paybylink"],
    }],
)

for step in interaction.steps:
    if getattr(step, "type", None) == "text":
        print(step.text)
print(interaction)
```

For write operations, do not add mutation tools to the direct MCP allowlist. Instead, use the MCP Python client in the merchant application, collect the model's proposed tool and arguments, show an approval screen, then execute the approved call. See [Gemini remote MCP and function calling](https://ai.google.dev/gemini-api/docs/function-calling).

## Anthropic Messages API MCP connector

Install `anthropic` with `pip install anthropic`, set `ANTHROPIC_API_KEY` and `ANTHROPIC_MODEL`. The connector is currently a beta feature. This example also enables only read-only tools.

```python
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
```

For payment mutations, keep the direct connector allowlist read-only and route the proposed action through an application-level approval flow. See [Anthropic MCP connector docs](https://docs.anthropic.com/en/docs/agents-and-tools/mcp-connector).

## Ollama local models

Ollama's chat API supports function/tool calling; the merchant application connects to the MCP server, converts its tool schemas to Ollama function tools, and runs each returned call. This example allows read-only calls automatically, refuses production calls, and asks for explicit confirmation before a test mutation. It will never invoke direct PAN/CVV or saved-contract charging tools.

Install the client libraries and pull a tool-capable model:

```bash
pip install mcp ollama
ollama pull qwen3
```

```python
import asyncio
import json
import os

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from ollama import AsyncClient

READ_ONLY = {
    "npg_get_order",
    "npg_get_operation",
    "npg_list_payment_methods",
    "npg_get_paybylink",
}
NEVER_CALL = {
    "npg_s2s_init",
    "npg_s2s_pay",
    "npg_legacy_contract_payment",
}


async def main():
    headers = {"Authorization": f"Bearer {os.environ['NPG_MCP_AUTH_TOKEN']}"}
    model = os.getenv("OLLAMA_MODEL", "qwen3")
    ollama = AsyncClient(host=os.getenv("OLLAMA_HOST", "http://localhost:11434"))
    async with streamablehttp_client(
        os.environ["NPG_MCP_URL"], headers=headers
    ) as (read, write, _):
        async with ClientSession(read, write) as mcp:
            await mcp.initialize()
            listed = await mcp.list_tools()
            available = [tool for tool in listed.tools if tool.name not in NEVER_CALL]
            tools = [{
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description or "NPG gateway operation",
                    "parameters": tool.inputSchema,
                },
            } for tool in available]
            messages = [{
                "role": "user",
                "content": (
                    "Create a TEST HPP order for ORDER1002, EUR 10.00. "
                    f"Return URL: {os.environ['NPG_RETURN_URL']}. "
                    f"Cancel URL: {os.environ['NPG_CANCEL_URL']}. "
                    f"Notification URL: {os.environ['NPG_NOTIFICATION_URL']}."
                ),
            }]
            for _ in range(8):
                reply = await ollama.chat(model=model, messages=messages, tools=tools)
                messages.append(reply.message)
                calls = reply.message.tool_calls or []
                if not calls:
                    print(reply.message.content)
                    return
                for call in calls:
                    name = call.function.name
                    arguments = call.function.arguments
                    if name in NEVER_CALL:
                        result_text = "Rejected: this payment tool is never exposed to the LLM client."
                    elif arguments.get("environment", "test") != "test":
                        result_text = "Rejected: this example permits test environment calls only."
                    elif name not in READ_ONLY:
                        print("Proposed test action:", name)
                        print(json.dumps(arguments, indent=2))
                        approve = input("Type APPROVE TEST to run these exact arguments: ").strip()
                        if approve != "APPROVE TEST":
                            result_text = "The merchant operator declined this action."
                        else:
                            result = await mcp.call_tool(name, arguments)
                            result_text = "\n".join(
                                item.text for item in result.content if getattr(item, "text", None)
                            )
                    else:
                        result = await mcp.call_tool(name, arguments)
                        result_text = "\n".join(
                            item.text for item in result.content if getattr(item, "text", None)
                        )
                    messages.append({
                        "role": "tool",
                        "tool_name": name,
                        "content": result_text,
                    })
            raise RuntimeError("Tool loop reached its maximum number of iterations")


asyncio.run(main())
```

This uses the Ollama Python SDK's documented tool-call format and the MCP Python SDK's Streamable HTTP client. See [Ollama tool calling](https://docs.ollama.com/capabilities/tool-calling).

## Direct MCP client without a provider connector

For maximum control, use the MCP client directly from your merchant application. The included [`client.py`](../client.py) reads `NPG_MCP_URL` and `NPG_MCP_AUTH_TOKEN`, lists tools, or calls a selected tool with JSON arguments. This is also the preferred pattern for Gemini and Anthropic write operations because it lets your application approve the exact tool call before forwarding the result to the model.
