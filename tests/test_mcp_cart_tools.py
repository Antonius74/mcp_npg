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

"""Tests for the cart mutation MCP tools: add / remove / update."""

import asyncio

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from merchant_mcp.merchants import DEFAULT_MERCHANT


def _call(mcp, name, args):
    _content, structured = asyncio.run(mcp.call_tool(name, args))
    return structured


def _grand_total(checkout: dict) -> int:
    return next(t["amount"] for t in checkout["totals"] if t["type"] == "total")


def _two_product_ids():
    # Purchasable ids of the fake module catalog (see conftest.CATALOG).
    return "101", "102"


def test_add_creates_checkout_on_first_call(registry, mcp):
    product_id, _ = _two_product_ids()

    checkout = _call(mcp, "add_to_checkout", {"merchant": DEFAULT_MERCHANT, "product_id": product_id})

    assert checkout["id"]
    assert len(checkout["line_items"]) == 1
    # The freshly created checkout is now resolvable via the registry index.
    assert registry.merchant_for_checkout(checkout["id"]).handle == DEFAULT_MERCHANT


def test_second_add_reuses_checkout_and_aggregates_quantity(registry, mcp):
    product_id, _ = _two_product_ids()

    first = _call(mcp, "add_to_checkout", {"merchant": DEFAULT_MERCHANT, "product_id": product_id})
    second = _call(mcp, "add_to_checkout", {"checkout_id": first["id"], "product_id": product_id})

    assert second["id"] == first["id"]
    assert len(second["line_items"]) == 1
    assert second["line_items"][0]["quantity"] == 2


def test_add_without_merchant_or_checkout_errors(mcp):
    with pytest.raises(ToolError, match="merchant is required"):
        asyncio.run(mcp.call_tool("add_to_checkout", {"product_id": "SHOE-001"}))


def test_remove_deletes_line_item_and_recomputes_totals(registry, mcp):
    p1, p2 = _two_product_ids()

    c = _call(mcp, "add_to_checkout", {"merchant": DEFAULT_MERCHANT, "product_id": p1})
    c = _call(mcp, "add_to_checkout", {"checkout_id": c["id"], "product_id": p2})
    total_two_items = _grand_total(c)

    c = _call(mcp, "remove_from_checkout", {"checkout_id": c["id"], "product_id": p2})

    assert len(c["line_items"]) == 1
    assert _grand_total(c) < total_two_items


def test_update_changes_quantity_and_recomputes_totals(registry, mcp):
    product_id, _ = _two_product_ids()

    c = _call(mcp, "add_to_checkout", {"merchant": DEFAULT_MERCHANT, "product_id": product_id})
    unit_total = _grand_total(c)

    c = _call(mcp, "update_checkout", {"checkout_id": c["id"], "product_id": product_id, "quantity": 3})

    assert c["line_items"][0]["quantity"] == 3
    assert _grand_total(c) == unit_total * 3


def test_mutations_on_unknown_checkout_error(mcp):
    with pytest.raises(ToolError, match="Unknown checkout"):
        asyncio.run(mcp.call_tool("remove_from_checkout", {"checkout_id": "x", "product_id": "y"}))
    with pytest.raises(ToolError, match="Unknown checkout"):
        asyncio.run(mcp.call_tool("update_checkout", {"checkout_id": "x", "product_id": "y", "quantity": 2}))
