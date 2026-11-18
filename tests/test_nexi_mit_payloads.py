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

"""Unit tests for the Nexi MIT payload builder (phase 2)."""

import pytest
from ucp_sdk.models.schemas.shopping.types.payment_instrument import (
    PaymentInstrument,
)

from merchant_mcp.payments.exceptions import PaymentValidationError
from merchant_mcp.payments.models import PaymentContext
from merchant_mcp.payments.psp.nexi.payloads import build_mit_order_payload
from merchant_mcp.payments.psp.nexi.settings import NexiSettings

SETTINGS = NexiSettings.from_env(
    {
        "NEXI_XPAY_API_KEY": "key",
        "NEXI_XPAY_MERCHANT_URL": "https://shop.example",
    }
)

CONTRACT_ID = "C2834987"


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


class TestBuildMitOrderPayload:
    def test_full_payload_structure(self):
        payload = build_mit_order_payload(make_context(), SETTINGS, CONTRACT_ID)

        order = payload["order"]
        assert order["orderId"].startswith("ucp")
        assert order["amount"] == "2350"
        assert order["currency"] == "EUR"
        assert order["description"] == "Checkout demo"
        assert order["customerInfo"] == {
            "cardHolderName": "Mario Rossi",
            "cardHolderEmail": "mario.rossi@example.com",
        }

        # contractId and captureType are top-level, not under paymentSession.
        assert payload["contractId"] == CONTRACT_ID
        assert payload["captureType"] == "IMPLICIT"
        assert "paymentSession" not in payload
        assert "recurrence" not in payload

    def test_capture_type_follows_settings(self):
        settings = NexiSettings.from_env(
            {"NEXI_XPAY_API_KEY": "key", "NEXI_MIT_CAPTURE_TYPE": "EXPLICIT"}
        )
        payload = build_mit_order_payload(make_context(), settings, CONTRACT_ID)
        assert payload["captureType"] == "EXPLICIT"

    def test_contract_id_is_trimmed(self):
        payload = build_mit_order_payload(
            make_context(), SETTINGS, "  C2834987  "
        )
        assert payload["contractId"] == "C2834987"

    def test_missing_buyer_email_falls_back(self):
        payload = build_mit_order_payload(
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
            build_mit_order_payload(make_context(**overrides), SETTINGS, CONTRACT_ID)

    @pytest.mark.parametrize("contract_id", ["", "   ", None])
    def test_missing_contract_id_raises(self, contract_id):
        with pytest.raises(PaymentValidationError):
            build_mit_order_payload(make_context(), SETTINGS, contract_id)

    def test_contract_id_too_long_raises(self):
        with pytest.raises(PaymentValidationError):
            build_mit_order_payload(make_context(), SETTINGS, "C" * 19)
