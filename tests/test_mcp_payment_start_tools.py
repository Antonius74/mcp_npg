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

"""Tests for update_customer_details and start_payment MCP tools."""

import asyncio

import pytest
from mcp.server.fastmcp.exceptions import ToolError

import merchant_mcp.server as server
from merchant_mcp.constants import DEMO_BUYER_EMAIL
from merchant_mcp.merchants import DEFAULT_MERCHANT


def _call(mcp, name, args):
    _content, structured = asyncio.run(mcp.call_tool(name, args))
    # start_payment / update_customer_details return a union, which FastMCP
    # wraps under a "result" key. Checkout-only tools are not wrapped.
    return structured["result"] if set(structured) == {"result"} else structured


def _new_checkout(registry, mcp):
    checkout = _call(mcp, "add_to_checkout", {"merchant": DEFAULT_MERCHANT, "product_id": "101"})
    return checkout["id"]


def test_start_payment_demo_autofill_succeeds(registry, mcp):
    checkout_id = _new_checkout(registry, mcp)

    result = _call(mcp, "start_payment", {"checkout_id": checkout_id})

    assert result["status"] == "ready_for_complete"
    # Demo autofill path is reachable: buyer email was filled with the placeholder.
    assert result["buyer"]["email"] == DEMO_BUYER_EMAIL


def test_update_customer_details_sets_buyer_and_starts_payment(registry, mcp):
    checkout_id = _new_checkout(registry, mcp)

    result = _call(
        mcp,
        "update_customer_details",
        {
            "checkout_id": checkout_id,
            "first_name": "Mario",
            "last_name": "Rossi",
            "street_address": "Via Test 1",
            "address_locality": "Roma",
            "address_region": "RM",
            "postal_code": "00100",
            "address_country": "IT",
            "email": "mario@example.com",
        },
    )

    # Proves the internal start_payment call: we get a payment-ready checkout back.
    assert result["status"] == "ready_for_complete"
    assert result["buyer"]["email"] == "mario@example.com"


def test_start_payment_requires_more_info_without_autofill(monkeypatch, registry, mcp):
    monkeypatch.setattr(server, "DEMO_AUTO_FILL_CUSTOMER_DETAILS", False)
    checkout_id = _new_checkout(registry, mcp)

    result = _call(mcp, "start_payment", {"checkout_id": checkout_id})

    assert result["status"] == "requires_more_info"
    assert "email" in result["message"].lower()


def test_start_payment_unknown_checkout_errors(mcp):
    with pytest.raises(ToolError, match="Unknown checkout"):
        asyncio.run(mcp.call_tool("start_payment", {"checkout_id": "missing"}))


def test_update_customer_details_is_callable_with_the_checkout_id_alone(registry, mcp):
    """The address fields are optional on purpose: the consumer fills them in
    from the address the user picked, and the model is told to pass none of
    its own. When they were required the model could not obey that and stopped
    calling the tool at all -- the checkout got stuck asking for an address
    the user had already given."""
    checkout_id = _new_checkout(registry, mcp)

    result = _call(mcp, "update_customer_details", {"checkout_id": checkout_id})

    assert result["status"] == "requires_more_info"


def test_update_customer_details_without_an_address_refuses_and_returns_the_checkout(
    registry, mcp
):
    """The refusal carries the checkout, so the client can keep showing the
    address card instead of leaving the user with nowhere to act."""
    checkout_id = _new_checkout(registry, mcp)

    result = _call(mcp, "update_customer_details", {"checkout_id": checkout_id})

    assert "address" in result["message"].lower()
    assert result["checkout"]["id"] == checkout_id
