"""Small CLI MCP client. Gateway credentials are prompted, never command args."""

import argparse
import asyncio
import getpass
import json
import os

from mcp_runtime import ClientCredentials, call_mcp_tool, list_mcp_tools, result_text


def main() -> None:
    parser = argparse.ArgumentParser(description="NPG MCP merchant client")
    parser.add_argument("tool", nargs="?", help="MCP tool to call; omit to list tools")
    parser.add_argument("arguments", nargs="?", default="{}", help="JSON tool arguments")
    parser.add_argument("--url", default=os.getenv("NPG_MCP_URL", "http://127.0.0.1:8082/mcp"))
    parser.add_argument("--environment", choices=["test", "production"], default="test")
    args = parser.parse_args()

    credentials = ClientCredentials(
        mcp_url=args.url,
        gateway_api_key="" if not args.tool else getpass.getpass("Nexi gateway API key: "),
        mcp_auth_token=getpass.getpass("MCP service bearer token: "),
        environment=args.environment,
    )

    async def run() -> None:
        if not args.tool:
            result = await list_mcp_tools(credentials)
            print(json.dumps([
                {"name": tool.name, "description": tool.description}
                for tool in result.tools
            ], indent=2))
            return
        output = await call_mcp_tool(credentials, args.tool, json.loads(args.arguments))
        print(result_text(output))

    asyncio.run(run())


if __name__ == "__main__":
    main()
