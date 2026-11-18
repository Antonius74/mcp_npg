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

"""Unit tests for GooglePayHandler."""

import asyncio
import json
import logging
from typing import Any

import pytest
from ucp_sdk.models.schemas.shopping.types.payment_instrument import (
    PaymentInstrument,
)

from merchant_mcp.payments import (
    PaymentHandlerRegistry,
    build_default_registry,
)
from merchant_mcp.payments.exceptions import (
    PaymentValidationError,
    UnsupportedHandlerError,
)
from merchant_mcp.payments.handlers.google_pay import GooglePayHandler
from merchant_mcp.payments.handlers.mock import MockPaymentHandler
from merchant_mcp.payments.models import (
    PaymentContext,
    PaymentResult,
    PaymentStatus,
)
from merchant_mcp.payments.psp.base import PspGateway

ENCRYPTED_TOKEN = '{"signature":"MEU...","protocolVersion":"ECv2","signedMessage":"..."}'

FULL_PAYMENT_DATA = {
    "apiVersion": 2,
    "apiVersionMinor": 0,
    "email": "buyer@example.com",
    "paymentMethodData": {
        "type": "CARD",
        "info": {"cardNetwork": "VISA", "cardDetails": "4242"},
        "tokenizationData": {
            "type": "PAYMENT_GATEWAY",
            "token": ENCRYPTED_TOKEN,
        },
    },
}


class FakeGateway(PspGateway):
    def __init__(self):
        self.calls: list[tuple[PaymentContext, dict[str, Any]]] = []

    async def pay_with_google_pay(self, context, googlepay_payment_data):
        self.calls.append((context, googlepay_payment_data))
        return PaymentResult(
            status=PaymentStatus.APPROVED, psp_operation_id="op_1"
        )


def make_instrument(credential: dict | None) -> PaymentInstrument:
    body = {
        "id": "pm_gpay_1",
        "handler_id": "google_pay",
        "type": "card",
        "brand": "visa",
        "last_digits": "4242",
    }
    if credential is not None:
        body["credential"] = credential
    return PaymentInstrument.model_validate(body)


def make_context(credential: dict | None) -> PaymentContext:
    return PaymentContext(
        instrument=make_instrument(credential),
        checkout_id="chk-1",
        amount=1000,
        currency="EUR",
    )


def process(handler: GooglePayHandler, credential: dict | None):
    return asyncio.run(handler.process(make_context(credential)))


class TestGooglePayHandler:
    def test_full_payment_data_in_token_is_passed_through(self, caplog):
        gateway = FakeGateway()
        handler = GooglePayHandler(gateway)
        credential = {
            "type": "PAYMENT_GATEWAY",
            "token": json.dumps(FULL_PAYMENT_DATA),
        }
        with caplog.at_level(
            logging.INFO,
            logger="merchant_mcp.payments.handlers.google_pay",
        ):
            result = process(handler, credential)
        assert result.approved
        _, payment_data = gateway.calls[0]
        assert payment_data == FULL_PAYMENT_DATA
        assert "full PaymentData" in caplog.text
        assert "forwarding redacted PaymentData" in caplog.text
        assert ENCRYPTED_TOKEN not in caplog.text

    def test_raw_encrypted_token_is_wrapped(self, caplog):
        gateway = FakeGateway()
        handler = GooglePayHandler(gateway)
        credential = {"type": "token", "token": ENCRYPTED_TOKEN}
        with caplog.at_level(
            logging.INFO,
            logger="merchant_mcp.payments.handlers.google_pay",
        ):
            result = process(handler, credential)
        assert result.approved
        _, payment_data = gateway.calls[0]
        assert payment_data["apiVersion"] == 2
        pmd = payment_data["paymentMethodData"]
        assert pmd["type"] == "CARD"
        assert pmd["info"] == {"cardNetwork": "VISA"}
        assert pmd["tokenizationData"] == {
            "type": "PAYMENT_GATEWAY",
            "token": ENCRYPTED_TOKEN,
        }
        assert "raw token" in caplog.text
        assert "wrapping it into minimal PaymentData" in caplog.text
        assert ENCRYPTED_TOKEN not in caplog.text

    def test_opaque_non_json_token_is_wrapped(self):
        gateway = FakeGateway()
        handler = GooglePayHandler(gateway)
        result = process(handler, {"type": "token", "token": "tok_opaque_1"})
        assert result.approved
        _, payment_data = gateway.calls[0]
        token = payment_data["paymentMethodData"]["tokenizationData"]["token"]
        assert token == "tok_opaque_1"

    def test_missing_credential_raises(self, caplog):
        handler = GooglePayHandler(FakeGateway())
        with caplog.at_level(
            logging.WARNING,
            logger="merchant_mcp.payments.handlers.google_pay",
        ):
            with pytest.raises(PaymentValidationError):
                process(handler, None)
        assert "missing its credential" in caplog.text

    def test_card_credential_is_rejected(self):
        handler = GooglePayHandler(FakeGateway())
        credential = {
            "type": "card",
            "card_number_type": "fpan",
            "number": "4242424242424242",
        }
        with pytest.raises(PaymentValidationError):
            process(handler, credential)

    def test_empty_token_raises(self, caplog):
        handler = GooglePayHandler(FakeGateway())
        with caplog.at_level(
            logging.WARNING,
            logger="merchant_mcp.payments.handlers.google_pay",
        ):
            with pytest.raises(PaymentValidationError):
                process(handler, {"type": "token", "token": "  "})
        assert "credential token is empty" in caplog.text

    def test_handler_id_override(self):
        handler = GooglePayHandler(
            FakeGateway(), handler_id="8c9202bd-63cc-4241"
        )
        registry = PaymentHandlerRegistry()
        registry.register(handler)
        assert registry.resolve("8c9202bd-63cc-4241") is handler


class TestDefaultRegistryWiring:
    def test_google_pay_registered_when_nexi_configured(self, monkeypatch):
        from merchant_mcp.payments.psp.nexi import settings as settings_mod

        monkeypatch.setenv("NEXI_XPAY_API_KEY", "test-key")
        settings_mod.load_settings.cache_clear()
        try:
            registry = build_default_registry()
            assert "google_pay" in registry.handler_ids
            assert isinstance(
                registry.resolve("google_pay"), GooglePayHandler
            )
        finally:
            settings_mod.load_settings.cache_clear()

    def test_demo_boots_without_nexi_configuration(self, monkeypatch):
        from merchant_mcp.payments.psp.nexi import settings as settings_mod

        monkeypatch.delenv("NEXI_XPAY_API_KEY", raising=False)
        settings_mod.load_settings.cache_clear()
        try:
            registry = build_default_registry()
            # The server still starts, but google_pay cannot be resolved:
            # an error is better than a silently mocked payment.
            assert "google_pay" not in registry.handler_ids
            assert isinstance(
                registry.resolve("mock_payment_handler"), MockPaymentHandler
            )
            with pytest.raises(UnsupportedHandlerError):
                registry.resolve("google_pay")
        finally:
            settings_mod.load_settings.cache_clear()
