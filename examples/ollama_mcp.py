"""Ollama tool loop with a local approval prompt for test mutations."""

import asyncio
import json
import os

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from ollama import AsyncClient

READ_ONLY = {
    "npg_get_order", "npg_get_operation",
    "npg_list_payment_methods", "npg_get_paybylink",
}
NEVER_CALL = {
    "npg_s2s_init", "npg_s2s_pay", "npg_legacy_contract_payment",
}


async def main() -> None:
    headers = {"Authorization": f"Bearer {os.environ['NPG_MCP_AUTH_TOKEN']}"}
    model = os.getenv("OLLAMA_MODEL", "qwen3")
    ollama = AsyncClient(host=os.getenv("OLLAMA_HOST", "http://localhost:11434"))

    async with streamablehttp_client(os.environ["NPG_MCP_URL"], headers=headers) as (
        read, write, _
    ):
        async with ClientSession(read, write) as mcp:
            await mcp.initialize()
            catalog = await mcp.list_tools()
            available = [tool for tool in catalog.tools if tool.name not in NEVER_CALL]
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
                    "Create a TEST HPP order ORDER1002 for EUR 10.00. "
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
                        content = "Rejected: sensitive payment tool is not available to this model."
                    elif arguments.get("environment", "test") != "test":
                        content = "Rejected: this sample permits test environment calls only."
                    elif name not in READ_ONLY:
                        print("Proposed test action:", name)
                        print(json.dumps(arguments, indent=2))
                        approved = input("Type APPROVE TEST to run these exact args: ").strip()
                        if approved != "APPROVE TEST":
                            content = "The merchant operator declined this test action."
                        else:
                            result = await mcp.call_tool(name, arguments)
                            content = "\n".join(
                                item.text for item in result.content
                                if getattr(item, "text", None)
                            )
                    else:
                        result = await mcp.call_tool(name, arguments)
                        content = "\n".join(
                            item.text for item in result.content
                            if getattr(item, "text", None)
                        )
                    messages.append({
                        "role": "tool", "tool_name": name, "content": content
                    })
            raise RuntimeError("Ollama tool loop exceeded eight iterations")


if __name__ == "__main__":
    asyncio.run(main())
