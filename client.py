"""MCP client for listing and invoking mcp_npg tools."""

import asyncio
import json
import os
import sys

from dotenv import load_dotenv
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client


async def main() -> None:
    load_dotenv()
    endpoint = os.getenv("NPG_MCP_URL", "http://localhost:8082/mcp")
    token = os.environ["NPG_MCP_AUTH_TOKEN"]
    headers = {"Authorization": f"Bearer {token}"}

    async with streamablehttp_client(endpoint, headers=headers) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            if len(sys.argv) == 1:
                catalog = await session.list_tools()
                print(json.dumps([
                    {"name": tool.name, "description": tool.description}
                    for tool in catalog.tools
                ], indent=2))
                return

            name = sys.argv[1]
            arguments = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
            result = await session.call_tool(name, arguments)
            output = {
                "isError": result.isError,
                "structuredContent": getattr(result, "structuredContent", None),
                "content": [
                    getattr(item, "text", str(item)) for item in result.content
                ],
            }
            print(json.dumps(output, indent=2, ensure_ascii=False, default=str))


if __name__ == "__main__":
    asyncio.run(main())
