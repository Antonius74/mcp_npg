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

"""Unit tests for the Nexi payload builders."""

import pytest
from ucp_sdk.models.schemas.shopping.types.payment_instrument import (
    PaymentInstrument,
)

from merchant_mcp.payments.exceptions import PaymentValidationError
from merchant_mcp.payments.models import PaymentContext
from merchant_mcp.payments.psp.nexi.payloads import (
    build_googlepay_order_payload,
    derive_holder_name,
    sanitize_order_id,
)
from merchant_mcp.payments.psp.nexi.settings import NexiSettings

SETTINGS = NexiSettings.from_env(
    {
        "NEXI_XPAY_API_KEY": "key",
        "NEXI_XPAY_MERCHANT_URL": "https://shop.example",
        "NEXI_XPAY_NOTIFICATION_URL": "https://shop.example/nexi/notify",
    }
)

GOOGLE_PAY_DATA = {
    "apiVersion": 2,
    "apiVersionMinor": 0,
    "paymentMethodData": {
        "type": "CARD",
        "tokenizationData": {"type": "PAYMENT_GATEWAY", "token": "{\"sig\":1}"},
    },
}


def make_context(**overrides) -> PaymentContext:
    instrument = PaymentInstrument.model_validate(
        {
            "id": "pm_1",
            "handler_id": "google_pay",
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


class TestHelpers:
    def test_sanitize_order_id_strips_and_prefixes(self):
        assert sanitize_order_id("c6a1bc1b-5ec3-477b") == "ucpc6a1bc1b5ec3477"
        assert (
            sanitize_order_id("16ca85c1-c96f-4592-834f-ebf12aca1666")
            == "ucp16ca85c1c96f459"
        )
        assert len(sanitize_order_id("c6a1bc1b-5ec3-477b-ae91")) <= 18

    def test_sanitize_order_id_empty_input_generates_one(self):
        order_id = sanitize_order_id("---")
        assert order_id.startswith("ucp")
        assert len(order_id) == 18

    def test_derive_holder_name(self):
        assert derive_holder_name("mario.rossi@example.com") == "Mario Rossi"
        assert derive_holder_name("giulia@example.com") == "Giulia"
        assert derive_holder_name("@") == "UCP Buyer"


class TestBuildGooglepayOrderPayload:
    def test_full_payload_structure(self):
        payload = build_googlepay_order_payload(
            make_context(), SETTINGS, GOOGLE_PAY_DATA
        )
        order = payload["order"]
        assert order["orderId"].startswith("ucp")
        assert order["amount"] == "2350"
        assert order["currency"] == "EUR"
        assert order["customerId"] == SETTINGS.googlepay_terminal_id
        assert order["customerInfo"] == {
            "cardHolderName": "Mario Rossi",
            "cardHolderEmail": "mario.rossi@example.com",
        }

        session = payload["paymentSession"]
        assert session["actionType"] == "PAY"
        assert session["amount"] == "2350"
        assert session["captureType"] == "EXPLICIT"
        assert session["recurrence"]["action"] == "NO_RECURRING"
        assert session["resultUrl"] == "https://shop.example/nexi/result"
        assert session["cancelUrl"] == "https://shop.example/nexi/cancel"
        assert session["notificationUrl"] == "https://shop.example/nexi/notify"

        gpay_data = payload["googlePayPaymentData"]
        assert gpay_data["paymentMethodData"] == GOOGLE_PAY_DATA["paymentMethodData"]
        assert gpay_data["email"] == "mario.rossi@example.com"

    def test_email_from_google_pay_data_is_preserved(self):
        data_with_email = {**GOOGLE_PAY_DATA, "email": "payer@gmail.com"}
        payload = build_googlepay_order_payload(
            make_context(), SETTINGS, data_with_email
        )
        assert payload["googlePayPaymentData"]["email"] == "payer@gmail.com"

    def test_missing_email_falls_back_to_buyer_email(self):
        payload = build_googlepay_order_payload(
            make_context(buyer_email=None), SETTINGS, GOOGLE_PAY_DATA
        )
        assert payload["googlePayPaymentData"]["email"] == "buyer@example.com"

    def test_notification_url_omitted_when_unset(self):
        settings = NexiSettings.from_env({"NEXI_XPAY_API_KEY": "key"})
        payload = build_googlepay_order_payload(
            make_context(), settings, GOOGLE_PAY_DATA
        )
        assert "notificationUrl" not in payload["paymentSession"]

    def test_missing_buyer_email_falls_back(self):
        payload = build_googlepay_order_payload(
            make_context(buyer_email=None), SETTINGS, GOOGLE_PAY_DATA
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
            build_googlepay_order_payload(
                make_context(**overrides), SETTINGS, GOOGLE_PAY_DATA
            )

    def test_missing_googlepay_data_raises(self):
        with pytest.raises(PaymentValidationError):
            build_googlepay_order_payload(make_context(), SETTINGS, {})
