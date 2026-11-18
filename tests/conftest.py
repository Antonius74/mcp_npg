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

"""Shared fixtures for the MCP server tests.

The tool tests run against the real ``PrestaShopStore`` with its HTTP client
pointed at ``FakeUcpModule``: an in-memory stand-in for the PrestaShop
``ucpconnector`` module behind ``httpx.MockTransport``. It implements only
what the store calls, with the module's observable behavior (blocks of a PUT
applied independently, no fulfillment method before an address, 404 on an
unknown session).
"""

import json
import re
import uuid

import httpx
import pytest
from ucp_sdk.models.schemas.shopping.fulfillment_resp import (
    Checkout as FulfillmentCheckout,
)

from merchant_mcp.merchants import (
    DEFAULT_MERCHANT,
    MerchantConfig,
    MerchantRegistry,
)
from merchant_mcp.prestashop_store import PrestaShopStore
from merchant_mcp.server import build_server

SHOP_URL = "http://shop.example"
# Purchasable ids, as the module exposes them: id -> (title, unit price in cents).
CATALOG = {
    "101": ("Kart helmet", 15000),
    "102": ("Racing gloves", 4500),
}
SHIPPING_OPTION = {"id": "1", "title": "Standard", "amount": 700}


def _error(status: int, content: str) -> httpx.Response:
    return httpx.Response(
        status,
        json={"messages": [{"type": "error", "code": "error", "content": content}]},
    )


class FakeUcpModule:
    """In-memory PrestaShop ``ucpconnector`` module."""

    def __init__(self) -> None:
        self.sessions: dict[str, dict] = {}

    # ------------------------------------------------------------ routing

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/ucp-catalog/search":
            return self._search(request.url.params.get("query", ""))

        match = re.fullmatch(r"/ucp/checkout-sessions(?:/([^/]+))?(/complete)?", path)
        if match is None:
            return _error(404, f"no route for {path}")
        session_id, complete = match.groups()
        body = request.read()
        payload = json.loads(body) if body else {}

        if session_id is None and request.method == "POST":
            return self._create(payload)
        session = self.sessions.get(session_id or "")
        if session is None:
            return _error(404, f"Checkout session {session_id} not found")
        if complete and request.method == "POST":
            return self._complete(session, payload)
        if request.method == "PUT":
            return self._update(session, payload)
        if request.method == "GET":
            return httpx.Response(200, json=self._present(session))
        return _error(405, f"{request.method} not allowed")

    # ----------------------------------------------------------- handlers

    def _search(self, query: str) -> httpx.Response:
        match = re.search(r"IN \(([^)]*)\)", query)
        ids = [i.strip() for i in match.group(1).split(",")] if match else []
        items = [
            {
                "id": int(pid),
                "title": CATALOG[pid][0],
                "price": CATALOG[pid][1],
                "currency": "EUR",
                "available_quantity": 5,
            }
            for pid in ids
            if pid in CATALOG
        ]
        return httpx.Response(200, json={"items": items})

    def _create(self, payload: dict) -> httpx.Response:
        session = {
            "id": uuid.uuid4().hex[:8],
            "items": {},
            "buyer": None,
            "destination_id": None,
            "option_id": None,
            "order": None,
            "payment_data": None,
        }
        error = self._set_items(session, payload.get("line_items") or [])
        if error:
            return error
        self.sessions[session["id"]] = session
        return httpx.Response(201, json=self._present(session))

    def _update(self, session: dict, payload: dict) -> httpx.Response:
        if "line_items" in payload:
            error = self._set_items(session, payload["line_items"])
            if error:
                return error
        if payload.get("buyer"):
            session["buyer"] = payload["buyer"]
        for method in (payload.get("fulfillment") or {}).get("methods") or []:
            if method.get("selected_destination_id"):
                session["destination_id"] = method["selected_destination_id"]
            for group in method.get("groups") or []:
                if group.get("selected_option_id"):
                    session["option_id"] = group["selected_option_id"]
        return httpx.Response(200, json=self._present(session))

    def _complete(self, session: dict, payload: dict) -> httpx.Response:
        if self._status(session) != "ready_for_complete":
            return _error(400, "Checkout is not ready for completion")
        session["payment_data"] = payload.get("payment_data")
        session["order"] = {
            "id": f"ord-{session['id']}",
            "permalink_url": f"{SHOP_URL}/order/{session['id']}",
        }
        return httpx.Response(200, json=self._present(session))

    @staticmethod
    def _set_items(session: dict, line_items: list) -> httpx.Response | None:
        items: dict[str, int] = {}
        for line in line_items:
            pid = str(line["item"]["id"])
            if pid not in CATALOG:
                return _error(400, f"Unknown product {pid}")
            items[pid] = int(line["quantity"])
        session["items"] = items
        return None

    # --------------------------------------------------------- rendering

    def _status(self, session: dict) -> str:
        if session["order"]:
            return "completed"
        if (
            session["buyer"]
            and session["buyer"].get("email")
            and session["destination_id"]
            and session["option_id"]
        ):
            return "ready_for_complete"
        return "incomplete"

    def _present(self, session: dict) -> dict:
        sid = session["id"]
        line_items = []
        subtotal = 0
        for index, (pid, quantity) in enumerate(session["items"].items()):
            title, price = CATALOG[pid]
            amount = price * quantity
            subtotal += amount
            line_items.append(
                {
                    "id": f"{sid}-{index}",
                    "item": {"id": pid, "title": title, "price": price},
                    "quantity": quantity,
                    "totals": [
                        {"type": "subtotal", "amount": amount},
                        {"type": "total", "amount": amount},
                    ],
                }
            )
        line_ids = [li["id"] for li in line_items]

        shipping = SHIPPING_OPTION["amount"] if session["option_id"] else 0
        totals = [{"type": "subtotal", "amount": subtotal}]
        if shipping:
            totals.append({"type": "fulfillment", "amount": shipping})
        totals.append({"type": "total", "amount": subtotal + shipping})

        if session["destination_id"] is None:
            # No address yet: the module lists what is available and stops.
            fulfillment = {
                "available_methods": [{"type": "shipping", "line_item_ids": line_ids}]
            }
        else:
            fulfillment = {
                "methods": [
                    {
                        "id": "shipping",
                        "type": "shipping",
                        "line_item_ids": line_ids,
                        "destinations": [{"id": session["destination_id"]}],
                        "selected_destination_id": session["destination_id"],
                        "groups": [
                            {
                                "id": "default",
                                "line_item_ids": line_ids,
                                "options": [
                                    {
                                        "id": SHIPPING_OPTION["id"],
                                        "title": SHIPPING_OPTION["title"],
                                        "totals": [
                                            {
                                                "type": "total",
                                                "amount": SHIPPING_OPTION["amount"],
                                            }
                                        ],
                                    }
                                ],
                                "selected_option_id": session["option_id"],
                            }
                        ],
                    }
                ]
            }

        body = {
            "ucp": {"version": "2026-01-23", "capabilities": []},
            "id": sid,
            "status": self._status(session),
            "currency": "EUR",
            "line_items": line_items,
            "totals": totals,
            "links": [],
            "payment": {"handlers": []},
            "fulfillment": fulfillment,
        }
        if session["buyer"]:
            body["buyer"] = session["buyer"]
        if session["order"]:
            body["order"] = session["order"]
        return body


@pytest.fixture
def ucp_module():
    """The fake PrestaShop module behind the store."""
    return FakeUcpModule()


@pytest.fixture
def registry(ucp_module):
    """A registry whose PrestaShopStore talks to the fake module."""
    store = PrestaShopStore(SHOP_URL, checkout_type=FulfillmentCheckout)
    store._client = httpx.Client(transport=httpx.MockTransport(ucp_module.handle))
    reg = MerchantRegistry()
    reg.add(MerchantConfig(handle=DEFAULT_MERCHANT, store=store))
    return reg


@pytest.fixture
def mcp(registry):
    """The merchant MCP server bound to the fake-module registry."""
    return build_server(registry)
