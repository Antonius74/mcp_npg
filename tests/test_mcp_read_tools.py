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

"""Tests for the read-only MCP tools: search_shopping_catalog, get_checkout."""

import asyncio

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from merchant_mcp.merchants import DEFAULT_MERCHANT
from merchant_mcp.server import _catalog_query_for_product_ids


def _call(mcp, name, args):
    # FastMCP.call_tool returns (content_blocks, structured_content).
    _content, structured = asyncio.run(mcp.call_tool(name, args))
    return structured


def _seed_checkout(registry):
    config = registry.resolve(DEFAULT_MERCHANT)
    checkout = config.store.add_to_checkout("101", 1)
    registry.register_checkout(checkout.id, DEFAULT_MERCHANT)
    return checkout


def test_search_returns_structured_products(mcp):
    result = _call(
        mcp,
        "search_shopping_catalog",
        {"merchant": DEFAULT_MERCHANT, "product_ids": ["101"]},
    )

    assert "results" in result
    assert len(result["results"]) == 1
    assert result["results"][0]["productID"] == "101"


def test_search_unknown_merchant_errors(mcp):
    with pytest.raises(ToolError, match="Unknown merchant 'nope'"):
        asyncio.run(
            mcp.call_tool(
                "search_shopping_catalog", {"merchant": "nope", "product_ids": ["1"]}
            )
        )


def test_search_rejects_non_numeric_product_ids(mcp):
    with pytest.raises(ToolError, match="Invalid product id"):
        asyncio.run(
            mcp.call_tool(
                "search_shopping_catalog",
                {"merchant": DEFAULT_MERCHANT, "product_ids": ["SHOE-001"]},
            )
        )


def test_catalog_query_uses_prestashop_placeholders():
    query = _catalog_query_for_product_ids(["2", "2", "7"])

    assert "{{DB_PREFIX}}product" in query
    assert "{{ID_LANG}}" in query
    assert "p.`id_product` IN (2, 7)" in query
    assert "ORDER BY FIELD(p.`id_product`, 2, 7)" in query


def test_get_checkout_returns_structured_checkout(registry, mcp):
    checkout = _seed_checkout(registry)

    result = _call(mcp, "get_checkout", {"checkout_id": checkout.id})

    assert result["id"] == checkout.id
    assert result["status"] == "incomplete"


def test_get_checkout_unknown_id_errors(mcp):
    with pytest.raises(ToolError, match="Unknown checkout 'missing'"):
        asyncio.run(mcp.call_tool("get_checkout", {"checkout_id": "missing"}))
