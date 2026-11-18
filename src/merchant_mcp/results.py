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

"""Typed control results returned by the merchant MCP tools."""

from typing import Literal

from pydantic import BaseModel
from ucp_sdk.models.schemas.shopping.checkout_resp import CheckoutResponse
from ucp_sdk.models.schemas.shopping.fulfillment_resp import (
    Checkout as FulfillmentCheckout,
)


class RequiresMoreInfo(BaseModel):
    """start_payment could not proceed: the checkout still needs input."""

    status: Literal["requires_more_info"] = "requires_more_info"
    message: str
    # The checkout as it stands, so the client can show WHAT is missing rather
    # than only say that something is. Without it a customer with no address
    # on file gets a refusal and no address card, and the flow dead-ends.
    #
    # FulfillmentCheckout and not CheckoutResponse, for the reason
    # test_tool_output_serialization documents: inside a union FastMCP
    # serializes by the declared model, and the base response drops the
    # fulfillment block -- which is exactly the part that carries the card.
    checkout: FulfillmentCheckout | None = None


class CompleteCheckoutSuccess(BaseModel):
    """Payment approved and order placed."""

    status: Literal["success"] = "success"
    checkout: CheckoutResponse


class CompleteCheckoutRedirect(BaseModel):
    """3DS (or equivalent) challenge: the consumer/frontend must redirect."""

    status: Literal["requires_redirect"] = "requires_redirect"
    redirect_url: str
    psp_operation_id: str | None = None
    message: str | None = None
    # The parked checkout, so the consumer sees the in-spec channel (status
    # "requires_escalation" with continue_url) and not only the out-of-band
    # redirect_url. Both fields live on the base CheckoutResponse, so the
    # union-serialization trap RequiresMoreInfo documents above does not bite
    # here -- test_mcp_complete_checkout asserts it rather than assuming it.
    checkout: CheckoutResponse | None = None


class CompleteCheckoutPending(BaseModel):
    """PSP accepted the request; final outcome arrives async (e.g. webhook).

    The order is NOT placed here: the consumer re-polls get_checkout.
    """

    status: Literal["pending"] = "pending"
    psp_operation_id: str | None = None
    message: str


class CompleteCheckoutError(BaseModel):
    """Payment did not go through (declined/validation)."""

    status: Literal["error"] = "error"
    message: str


CompleteCheckoutResult = (
    CompleteCheckoutSuccess
    | CompleteCheckoutRedirect
    | CompleteCheckoutPending
    | CompleteCheckoutError
)
