"""Run the standalone NPG/XPay MCP service over Streamable HTTP."""

import logging
import os
import sys

import uvicorn
from dotenv import load_dotenv
from starlette.responses import JSONResponse

from .auth import MerchantAuthMiddleware
from .server import build_server


def main() -> None:
    load_dotenv()
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        handlers=[logging.StreamHandler(sys.stderr)],
    )

    server = build_server()
    host = os.getenv("NPG_MCP_HOST", "127.0.0.1")
    port = int(os.getenv("NPG_MCP_PORT", "8082"))
    app = MerchantAuthMiddleware(
        server.streamable_http_app(), os.getenv("NPG_MCP_AUTH_TOKEN", "")
    )
    app.app.add_route(
        "/healthz",
        lambda request: JSONResponse({"status": "ok", "service": "mcp_npg"}),
        methods=["GET"],
    )

    logging.getLogger(__name__).info("NPG MCP server listening on http://%s:%s/mcp", host, port)
    uvicorn.run(app, host=host, port=port, log_level=os.getenv("LOG_LEVEL", "info").lower())


if __name__ == "__main__":
    main()
