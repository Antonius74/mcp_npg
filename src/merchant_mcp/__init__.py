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

"""UCP merchant MCP server.

Exposes the shopping tools over Streamable HTTP. ``server.py`` holds the tool
surface; every shop operation goes through ``PrestaShopStore``, built in
``merchants.py`` from ``PRESTASHOP_UCP_BASE``.
"""

from .server import build_server

__all__ = ["build_server"]
