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

"""Unit tests for the Nexi CIT (hosted payment page) payload builder.

The expected shape is the request verified by hand against the Nexi
staging terminal: that call created and then reused a contract with a 3DS
challenge on both legs.
"""

import pytest
from ucp_sdk.models.schemas.shopping.types.payment_instrument import (
    PaymentInstrument,
)

from merchant_mcp.payments.exceptions import PaymentValidationError
from merchant_mcp.payments.models import PaymentContext
from merchant_mcp.payments.psp.nexi.payloads import build_hpp_order_payload
from merchant_mcp.payments.psp.nexi.settings import NexiSettings

SETTINGS = NexiSettings.from_env(
    {
        "NEXI_XPAY_API_KEY": "key",
        "NEXI_XPAY_MERCHANT_URL": "https://shop.example",
        "NEXI_XPAY_RESULT_URL": "https://shop.example/ucp-order/{orderId}",
        "NEXI_XPAY_CANCEL_URL": "https://shop.example/ucp-cancel",
    }
)

CONTRACT_ID = "mondokartcit001"


def make_context(**overrides) -> PaymentContext:
    instrument = PaymentInstrument.model_validate(
        {
            "id": "pm_1",
            "handler_id": "nexi",
            "type": "card",
            "brand": "visa",
            "last_digits": "4242",
        }
    )
    defaults = dict(
        instrument=instrument,
        checkout_id="c6a1bc1b-5ec3-477b-ae91-c7237511c6c8",
        amount=2350,
        currency="eur",
        buyer_email="mario.rossi@example.com",
        description="Checkout demo",
    )
    defaults.update(overrides)
    return PaymentContext(**defaults)


class TestBuildHppOrderPayload:
    def test_full_payload_structure(self):
        payload = build_hpp_order_payload(make_context(), SETTINGS, CONTRACT_ID)

        order = payload["order"]
        assert order["orderId"].startswith("ucp")
        assert order["amount"] == "2350"
        assert order["currency"] == "EUR"
        assert order["description"] == "Checkout demo"
        assert order["customerInfo"] == {
            "cardHolderName": "Mario Rossi",
            "cardHolderEmail": "mario.rossi@example.com",
        }

        session = payload["paymentSession"]
        assert session["actionType"] == "PAY"
        assert session["amount"] == "2350"
        assert session["recurrence"] == {
            "action": "SUBSEQUENT_PAYMENT",
            "contractId": CONTRACT_ID,
            "contractType": "CIT",
        }
        assert session["captureType"] == "IMPLICIT"
        assert session["language"] == "ita"

    def test_order_amount_matches_session_amount(self):
        # Both are mandatory for Nexi and a mismatch is silently accepted,
        # so the equality is asserted rather than assumed.
        payload = build_hpp_order_payload(make_context(), SETTINGS, CONTRACT_ID)
        assert payload["order"]["amount"] == payload["paymentSession"]["amount"]

    def test_contract_id_lives_in_recurrence_not_top_level(self):
        # This is the difference from /orders/mit, where contractId and
        # captureType are top-level keys.
        payload = build_hpp_order_payload(make_context(), SETTINGS, CONTRACT_ID)
        assert "contractId" not in payload
        assert "captureType" not in payload

    def test_result_url_carries_the_order_id(self):
        payload = build_hpp_order_payload(make_context(), SETTINGS, CONTRACT_ID)
        order_id = payload["order"]["orderId"]
        session = payload["paymentSession"]
        assert session["resultUrl"] == f"https://shop.example/ucp-order/{order_id}"
        assert session["cancelUrl"] == "https://shop.example/ucp-cancel"
        assert "{orderId}" not in session["resultUrl"]

    def test_notification_url_is_never_sent(self):
        # Nothing serves it: the outcome is read back with GET /orders/{id}.
        settings = NexiSettings.from_env(
            {
                "NEXI_XPAY_API_KEY": "key",
                "NEXI_XPAY_NOTIFICATION_URL": "https://shop.example/notify",
            }
        )
        payload = build_hpp_order_payload(make_context(), settings, CONTRACT_ID)
        assert "notificationUrl" not in payload["paymentSession"]

    def test_exemptions_default_forces_the_challenge(self):
        payload = build_hpp_order_payload(make_context(), SETTINGS, CONTRACT_ID)
        assert payload["paymentSession"]["exemptions"] == "CHALLENGE_REQUESTED"

    def test_exemptions_and_capture_type_follow_settings(self):
        settings = NexiSettings.from_env(
            {
                "NEXI_XPAY_API_KEY": "key",
                "NEXI_CIT_EXEMPTIONS": "no_preference",
                "NEXI_CIT_CAPTURE_TYPE": "explicit",
            }
        )
        session = build_hpp_order_payload(
            make_context(), settings, CONTRACT_ID
        )["paymentSession"]
        assert session["exemptions"] == "NO_PREFERENCE"
        assert session["captureType"] == "EXPLICIT"

    def test_customer_id_omitted_when_not_configured(self):
        payload = build_hpp_order_payload(make_context(), SETTINGS, CONTRACT_ID)
        assert "customerId" not in payload["order"]

    def test_customer_id_sent_when_configured(self):
        settings = NexiSettings.from_env(
            {
                "NEXI_XPAY_API_KEY": "key",
                "NEXI_CIT_CUSTOMER_ID": "mondokartdemobuyer",
            }
        )
        payload = build_hpp_order_payload(make_context(), settings, CONTRACT_ID)
        assert payload["order"]["customerId"] == "mondokartdemobuyer"

    def test_contract_id_is_trimmed(self):
        payload = build_hpp_order_payload(
            make_context(), SETTINGS, f"  {CONTRACT_ID}  "
        )
        assert payload["paymentSession"]["recurrence"]["contractId"] == CONTRACT_ID

    def test_missing_buyer_email_falls_back(self):
        payload = build_hpp_order_payload(
            make_context(buyer_email=None), SETTINGS, CONTRACT_ID
        )
        info = payload["order"]["customerInfo"]
        assert info["cardHolderEmail"] == "buyer@example.com"
        assert info["cardHolderName"] == "Buyer"

    @pytest.mark.parametrize(
        "overrides",
        [
            {"checkout_id": None},
            {"amount": None},
            {"amount": 0},
            {"currency": None},
        ],
    )
    def test_missing_required_fields_raise(self, overrides):
        with pytest.raises(PaymentValidationError):
            build_hpp_order_payload(
                make_context(**overrides), SETTINGS, CONTRACT_ID
            )

    @pytest.mark.parametrize("contract_id", ["", "   ", None])
    def test_missing_contract_id_raises(self, contract_id):
        with pytest.raises(PaymentValidationError):
            build_hpp_order_payload(make_context(), SETTINGS, contract_id)

    def test_contract_id_too_long_raises(self):
        with pytest.raises(PaymentValidationError):
            build_hpp_order_payload(make_context(), SETTINGS, "C" * 19)
