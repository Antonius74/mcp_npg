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

"""Branch tests for the complete_checkout MCP tool using a fake processor."""

import asyncio

import pytest
from mcp.server.fastmcp.exceptions import ToolError
from ucp_sdk.models.schemas.shopping.types.postal_address import PostalAddress

from merchant_mcp.merchants import DEFAULT_MERCHANT
from merchant_mcp.server import build_server
from merchant_mcp.payments.exceptions import PspUpstreamError
from merchant_mcp.payments.models import PaymentResult, PaymentStatus

_INSTRUMENT = {
    "id": "pm_1",
    "handler_id": "nexi",
    "type": "card",
    "brand": "visa",
    "last_digits": "4242",
    "credential": {"type": "nexi_contract", "token": "C2834987"},
}


class FakeProcessor:
    def __init__(self, result: PaymentResult, reconciled: PaymentResult | None = None):
        self._result = result
        self._reconciled = reconciled
        self.calls = 0
        self.reconcile_calls = 0

    async def process_payment(self, *args, **kwargs):
        self.calls += 1
        return self._result

    async def reconcile_payment(self, instrument, *, checkout_id):
        self.reconcile_calls += 1
        if self._reconciled is None:
            raise AssertionError("reconcile_payment was not expected here")
        return self._reconciled


def _ready_checkout(registry):
    """Create a ready_for_complete checkout under the default merchant."""
    store = registry.resolve(DEFAULT_MERCHANT).store
    checkout = store.add_to_checkout("101", 1)
    registry.register_checkout(checkout.id, DEFAULT_MERCHANT)
    store.add_delivery_address(
        checkout.id,
        PostalAddress(
            street_address="Via Test 1",
            address_locality="Roma",
            postal_code="00100",
            address_country="IT",
        ),
        buyer={"email": "buyer@example.com"},
    )
    assert store.get_checkout(checkout.id).status == "ready_for_complete"
    return checkout.id


def _complete(registry, processor_result):
    mcp = build_server(registry, FakeProcessor(processor_result))
    checkout_id = _ready_checkout(registry)
    _content, structured = asyncio.run(
        mcp.call_tool(
            "complete_checkout",
            {"checkout_id": checkout_id, "payment_data": _INSTRUMENT},
        )
    )
    return structured["result"], checkout_id


_REDIRECT = PaymentResult(
    status=PaymentStatus.REQUIRES_REDIRECT,
    message="3ds",
    redirect_url="https://3ds.example/go",
)


def _escalate_then_read(registry, reconciled: PaymentResult):
    """Park a checkout on the 3DS handoff, then read it back once.

    Reading is what settles it: no webhook exists, so the outcome enters the
    system only when someone asks for the checkout.
    """
    processor = FakeProcessor(_REDIRECT, reconciled=reconciled)
    mcp = build_server(registry, processor)
    checkout_id = _ready_checkout(registry)
    asyncio.run(
        mcp.call_tool(
            "complete_checkout",
            {"checkout_id": checkout_id, "payment_data": _INSTRUMENT},
        )
    )
    _content, checkout = asyncio.run(
        mcp.call_tool("get_checkout", {"checkout_id": checkout_id})
    )
    # get_checkout declares a single return type, so the structured output is
    # the checkout itself, not a {"result": ...} envelope like the unions.
    return checkout, checkout_id, processor


def test_approved_places_order(registry):
    result, checkout_id = _complete(
        registry,
        PaymentResult(status=PaymentStatus.APPROVED, message="ok", psp_operation_id="op_9"),
    )

    assert result["status"] == "success"
    assert result["checkout"]["status"] == "completed"
    assert result["checkout"]["order"]["id"]
    # The order is placed on the merchant: reading the checkout back shows it.
    placed = registry.resolve(DEFAULT_MERCHANT).store.get_checkout(checkout_id)
    assert placed.status == "completed"
    assert placed.order is not None


def test_declined_returns_error_and_no_order(registry):
    result, checkout_id = _complete(
        registry, PaymentResult(status=PaymentStatus.DECLINED, message="no funds")
    )

    assert result["status"] == "error"
    assert result["message"] == "no funds"
    assert registry.resolve(DEFAULT_MERCHANT).store.get_checkout(checkout_id) is not None


def test_pending_returns_pending_and_no_order(registry):
    result, checkout_id = _complete(
        registry,
        PaymentResult(status=PaymentStatus.PENDING, message="awaiting", psp_operation_id="op_p"),
    )

    assert result["status"] == "pending"
    assert result["psp_operation_id"] == "op_p"
    assert registry.resolve(DEFAULT_MERCHANT).store.get_checkout(checkout_id) is not None


def test_missing_payment_data_errors(registry):
    mcp = build_server(registry, FakeProcessor(PaymentResult(status=PaymentStatus.APPROVED)))
    checkout_id = _ready_checkout(registry)

    with pytest.raises(ToolError, match="payment_data is required"):
        asyncio.run(mcp.call_tool("complete_checkout", {"checkout_id": checkout_id}))


def _redirect(registry):
    return _complete(
        registry,
        PaymentResult(
            status=PaymentStatus.REQUIRES_REDIRECT,
            message="3ds",
            redirect_url="https://3ds.example/go",
        ),
    )


def test_redirect_returns_requires_redirect_and_no_order(registry):
    result, checkout_id = _redirect(registry)

    assert result["status"] == "requires_redirect"
    assert result["redirect_url"] == "https://3ds.example/go"
    assert registry.resolve(DEFAULT_MERCHANT).store.get_checkout(checkout_id) is not None


def test_redirect_parks_the_checkout_in_requires_escalation(registry):
    _result, checkout_id = _redirect(registry)

    parked = registry.resolve(DEFAULT_MERCHANT).store.get_checkout(checkout_id)
    assert parked.status == "requires_escalation"
    assert str(parked.continue_url).rstrip("/") == "https://3ds.example/go"
    # The instrument is on the checkout BEFORE the outcome is known, so the
    # parked checkout says which card is being authenticated.
    assert parked.payment.selected_instrument_id == "pm_1"
    assert parked.payment.instruments
    assert parked.order is None


def test_redirect_payload_carries_the_escalated_checkout(registry):
    # The in-spec channel is checkout.continue_url, not the out-of-band
    # redirect_url. This asserts the union serialization keeps both fields
    # instead of assuming it (see results.py).
    result, _checkout_id = _redirect(registry)

    assert result["checkout"]["status"] == "requires_escalation"
    assert (
        str(result["checkout"]["continue_url"]).rstrip("/")
        == "https://3ds.example/go"
    )


def test_reconciliation_places_the_order_once_nexi_authorizes(registry):
    checkout, checkout_id, processor = _escalate_then_read(
        registry,
        PaymentResult(status=PaymentStatus.APPROVED, psp_operation_id="op_ok"),
    )

    assert processor.reconcile_calls == 1
    assert checkout["status"] == "completed"
    assert checkout["order"]["id"]
    store = registry.resolve(DEFAULT_MERCHANT).store
    assert store.get_payment_operation(checkout_id) == "op_ok"


def test_reconciliation_leaves_the_checkout_escalated_while_pending(registry):
    checkout, _checkout_id, processor = _escalate_then_read(
        registry, PaymentResult(status=PaymentStatus.PENDING, message="wait")
    )

    assert processor.reconcile_calls == 1
    # Still waiting for the buyer: the handoff URL must survive the read.
    assert checkout["status"] == "requires_escalation"
    assert checkout["order"] is None
    assert checkout["continue_url"]


def test_a_refusal_makes_the_checkout_payable_again_with_a_reason(registry):
    checkout, _checkout_id, _processor = _escalate_then_read(
        registry,
        PaymentResult(status=PaymentStatus.DECLINED, message="3DS failed"),
    )

    assert checkout["status"] != "requires_escalation"
    assert checkout["order"] is None
    messages = checkout["messages"]
    assert messages and messages[0]["code"] == "payment_declined"
    assert messages[0]["severity"] == "requires_buyer_input"
    assert "3DS failed" in messages[0]["content"]


def test_reading_a_settled_checkout_does_not_reconcile_again(registry):
    processor = FakeProcessor(
        _REDIRECT,
        reconciled=PaymentResult(
            status=PaymentStatus.APPROVED, psp_operation_id="op_ok"
        ),
    )
    mcp = build_server(registry, processor)
    checkout_id = _ready_checkout(registry)
    asyncio.run(
        mcp.call_tool(
            "complete_checkout",
            {"checkout_id": checkout_id, "payment_data": _INSTRUMENT},
        )
    )
    asyncio.run(mcp.call_tool("get_checkout", {"checkout_id": checkout_id}))

    assert processor.reconcile_calls == 1


def test_an_unreadable_psp_leaves_the_checkout_untouched(registry):
    # A GET that fails must never unblock a checkout, nor break the read.
    class ExplodingProcessor(FakeProcessor):
        async def reconcile_payment(self, instrument, *, checkout_id):
            self.reconcile_calls += 1
            raise PspUpstreamError("Nexi unreachable", status_code=502)

    processor = ExplodingProcessor(_REDIRECT)
    mcp = build_server(registry, processor)
    checkout_id = _ready_checkout(registry)
    asyncio.run(
        mcp.call_tool(
            "complete_checkout",
            {"checkout_id": checkout_id, "payment_data": _INSTRUMENT},
        )
    )
    _content, checkout = asyncio.run(
        mcp.call_tool("get_checkout", {"checkout_id": checkout_id})
    )

    assert processor.reconcile_calls == 1
    assert checkout["status"] == "requires_escalation"
    assert checkout["order"] is None
