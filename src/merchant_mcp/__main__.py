# Copyright 2026 UCP Authors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Run the merchant MCP server over HTTP: ``uv run merchant_mcp``."""

import logging
import os
import sys

import uvicorn
from dotenv import load_dotenv
from starlette.responses import JSONResponse

from .s2s_auth import S2SAuthMiddleware
from .server import build_server


def main() -> None:
    # Standalone process: nothing inherits the agent's environment anymore, so
    # the Nexi keys must be loaded here or build_server() registers only the
    # mock payment handler and complete_checkout fails with 'nexi' unsupported.
    load_dotenv()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        handlers=[
            logging.StreamHandler(sys.stderr),
        ],
    )
    mcp = build_server()
    host = os.getenv("MCP_MERCHANT_HOST", "127.0.0.1")
    port = int(os.getenv("MCP_MERCHANT_PORT", "8082"))
    logging.getLogger(__name__).info(
        "[MCP-SERVER] starting on http://%s:%s%s",
        host,
        port,
        mcp.settings.streamable_http_path,
    )

    # Do not use mcp.run(): it builds uvicorn internally and does not accept
    # middleware. To put the gate IN FRONT OF the tools - rather than inside one
    # of them - get the ASGI app and wrap it.
    app = S2SAuthMiddleware(mcp.streamable_http_app())
    app.app.add_route(
        "/healthz",
        lambda request: JSONResponse({"status": "ok", "service": "ucp-merchant-mcp"}),
        methods=["GET"],
    )
    uvicorn.run(app, host=host, port=port, log_level=mcp.settings.log_level.lower())


if __name__ == "__main__":
    main()
