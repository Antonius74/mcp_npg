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

"""The fulfillment block must survive FastMCP serialization.

With a UNION return annotation, FastMCP serializes according to the declared
model and drops extra fields: annotating `CheckoutResponse` (where
`fulfillment` is NOT a declared field) made the destinations disappear
between merchant server and client, and the in-chat address picker never
showed up.
"""

from mcp.server.fastmcp.utilities.func_metadata import func_metadata
from ucp_sdk.models.schemas.shopping.checkout_resp import CheckoutResponse
from ucp_sdk.models.schemas.shopping.fulfillment_resp import (
    Checkout as FulfillmentCheckout,
)

from merchant_mcp.results import (
    CompleteCheckoutRedirect,
    CompleteCheckoutResult,
    RequiresMoreInfo,
)

CHECKOUT_WITH_DESTINATIONS = {
    "ucp": {"version": "2026-01-23", "capabilities": []},
    "id": "chk-1",
    "line_items": [],
    "status": "incomplete",
    "currency": "EUR",
    "totals": [{"type": "total", "amount": 1000}],
    "links": [],
    "payment": {"handlers": []},
    "fulfillment": {
        "available_methods": [{"type": "shipping", "line_item_ids": ["19"]}],
        "methods": [
            {
                "id": "shipping",
                "type": "shipping",
                "line_item_ids": ["19"],
                "destinations": [
                    {
                        "id": "43",
                        "street_address": "Via Roma 1",
                        "address_locality": "Milano",
                        "postal_code": "20121",
                        "address_country": "IT",
                    }
                ],
                "selected_destination_id": "43",
                "groups": [
                    {
                        "id": "default",
                        "line_item_ids": ["19"],
                        "options": [
                            {
                                "id": "1",
                                "title": "BRT",
                                "carrier": "BRT",
                                "totals": [{"type": "total", "amount": 610}],
                            }
                        ],
                        "selected_option_id": "1",
                    }
                ],
            }
        ],
    },
}


def _destinations_after_serialization(return_annotation) -> list:
    """The destinations that survive FastMCP with this annotation."""

    def tool(): ...

    tool.__annotations__["return"] = return_annotation
    checkout = FulfillmentCheckout.model_validate(CHECKOUT_WITH_DESTINATIONS)

    result = func_metadata(tool).convert_result(checkout)
    payload = result[1] if isinstance(result, tuple) else result
    # FastMCP wraps under "result" when the annotation is a union; the agent
    # already unwraps it (adk_consumer._capture_ucp_payload).
    inner = payload.get("result", payload)
    methods = (inner.get("fulfillment") or {}).get("methods") or [{}]
    return methods[0].get("destinations") or []


def test_union_annotation_keeps_the_destinations():
    """The signature of the start_payment / update_customer_details tools."""
    destinations = _destinations_after_serialization(
        FulfillmentCheckout | RequiresMoreInfo
    )

    assert [d["id"] for d in destinations] == ["43"]


def test_plain_annotation_keeps_the_destinations():
    """The signature of the other checkout tools: extras survive here."""
    destinations = _destinations_after_serialization(CheckoutResponse)

    assert [d["id"] for d in destinations] == ["43"]


def test_union_over_the_base_response_drops_them():
    """The bug: CheckoutResponse inside a union loses the fulfillment.

    Not the behavior we want; it is why the two union tools are annotated with
    FulfillmentCheckout. If FastMCP ever changes and keeps extras here too,
    this test will flag it.
    """
    assert _destinations_after_serialization(CheckoutResponse | RequiresMoreInfo) == []


def test_requires_more_info_keeps_the_destinations_it_carries():
    """The "something is missing" branch of the union carries the checkout:
    that is how a customer with no addresses sees the card to enter one. If
    the field were typed CheckoutResponse, the fulfillment would disappear
    here exactly as in test_union_over_the_base_response_drops_them, and the
    card would stay invisible."""

    def tool(): ...

    tool.__annotations__["return"] = FulfillmentCheckout | RequiresMoreInfo
    refusal = RequiresMoreInfo(
        message="Provide a fulfillment address",
        checkout=FulfillmentCheckout.model_validate(CHECKOUT_WITH_DESTINATIONS),
    )

    result = func_metadata(tool).convert_result(refusal)
    payload = result[1] if isinstance(result, tuple) else result
    inner = payload.get("result", payload)
    methods = (inner["checkout"].get("fulfillment") or {}).get("methods") or [{}]

    assert [d["id"] for d in methods[0]["destinations"]] == ["43"]


def test_complete_checkout_redirect_drops_the_fulfillment_it_carries():
    """The escalated checkout reaches the client WITHOUT its fulfillment block.

    complete_checkout answers with a union, and CompleteCheckoutRedirect types
    its ``checkout`` as the base CheckoutResponse, where ``fulfillment`` is an
    extra -- so it is dropped, exactly as in
    test_union_over_the_base_response_drops_them. ``status`` and
    ``continue_url`` survive because the base model declares them, which is why
    the escalation itself works and this loss goes unnoticed.

    Nothing downstream reads the address off an escalated checkout, so this is
    not a defect in the payment flow. It is pinned because the chat client must
    not read the missing block as "the delivery address was lost": doing so
    brought the address card back the moment the buyer returned from the 3DS
    challenge, since get_checkout is annotated plainly and its destinations do
    survive.

    If this ever starts failing, the guard in ChatPage is free to go.
    """

    def tool(): ...

    tool.__annotations__["return"] = CompleteCheckoutResult
    redirect = CompleteCheckoutRedirect(
        redirect_url="https://xpay.example/hpp/abc",
        checkout=FulfillmentCheckout.model_validate(CHECKOUT_WITH_DESTINATIONS),
    )

    result = func_metadata(tool).convert_result(redirect)
    payload = result[1] if isinstance(result, tuple) else result
    inner = payload.get("result", payload)

    assert inner["status"] == "requires_redirect"
    assert "fulfillment" not in inner["checkout"]
