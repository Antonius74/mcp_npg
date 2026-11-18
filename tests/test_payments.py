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

"""Unit tests for the payments package (steps 1-2)."""

import asyncio

import pytest
from ucp_sdk.models.schemas.shopping.types.payment_instrument import (
    PaymentInstrument,
)

from merchant_mcp.payments import (
    PaymentContext,
    PaymentDeclinedError,
    PaymentHandlerRegistry,
    PaymentProcessor,
    PaymentResult,
    PaymentStatus,
    ThreeDSRedirectRequired,
    UnsupportedHandlerError,
    build_default_registry,
)
from merchant_mcp.payments.handlers.base import PaymentHandler
from merchant_mcp.payments.handlers.mock import MockPaymentHandler


def make_instrument(handler_id: str = "mock_payment_handler") -> PaymentInstrument:
    """Build a minimal valid UCP card payment instrument."""
    return PaymentInstrument.model_validate(
        {
            "id": "pm_test_1",
            "handler_id": handler_id,
            "type": "card",
            "brand": "visa",
            "last_digits": "4242",
            "credential": {"type": "token", "token": "tok_test_123"},
        }
    )


class DecliningHandler(PaymentHandler):
    handler_id = "always_declines"

    async def process(self, context: PaymentContext) -> PaymentResult:
        raise PaymentDeclinedError("Insufficient funds.")


class RedirectingHandler(PaymentHandler):
    handler_id = "always_redirects"

    async def process(self, context: PaymentContext) -> PaymentResult:
        raise ThreeDSRedirectRequired("https://psp.example/3ds/challenge")


class TestModels:
    def test_context_exposes_handler_id(self):
        ctx = PaymentContext(instrument=make_instrument("google_pay"))
        assert ctx.handler_id == "google_pay"

    def test_result_approved_property(self):
        assert PaymentResult(status=PaymentStatus.APPROVED).approved
        assert not PaymentResult(status=PaymentStatus.DECLINED).approved


class TestRegistry:
    def test_resolves_exact_handler_id(self):
        registry = PaymentHandlerRegistry()
        handler = DecliningHandler()
        registry.register(handler)
        assert registry.resolve("always_declines") is handler

    def test_unknown_handler_never_falls_back(self):
        registry = PaymentHandlerRegistry()
        registry.register(MockPaymentHandler())
        with pytest.raises(UnsupportedHandlerError):
            registry.resolve("unknown_handler")
        with pytest.raises(UnsupportedHandlerError):
            registry.resolve(None)

    def test_raises_on_empty_registry(self):
        registry = PaymentHandlerRegistry()
        with pytest.raises(UnsupportedHandlerError):
            registry.resolve("unknown_handler")

    def test_mock_must_be_requested_explicitly(self):
        registry = build_default_registry()
        assert isinstance(
            registry.resolve("mock_payment_handler"), MockPaymentHandler
        )
        with pytest.raises(UnsupportedHandlerError):
            registry.resolve("anything_at_all")


class TestProcessor:
    def test_mock_handler_approves(self):
        processor = PaymentProcessor(build_default_registry())
        result = asyncio.run(processor.process_payment(make_instrument()))
        assert result.status is PaymentStatus.APPROVED
        assert result.approved

    def test_decline_is_mapped_to_result(self):
        registry = PaymentHandlerRegistry()
        registry.register(DecliningHandler())
        processor = PaymentProcessor(registry)
        result = asyncio.run(
            processor.process_payment(make_instrument("always_declines"))
        )
        assert result.status is PaymentStatus.DECLINED
        assert "Insufficient funds." in result.message

    def test_3ds_redirect_is_mapped_to_result(self):
        registry = PaymentHandlerRegistry()
        registry.register(RedirectingHandler())
        processor = PaymentProcessor(registry)
        result = asyncio.run(
            processor.process_payment(make_instrument("always_redirects"))
        )
        assert result.status is PaymentStatus.REQUIRES_REDIRECT
        assert result.redirect_url == "https://psp.example/3ds/challenge"

    def test_unknown_handler_propagates(self):
        processor = PaymentProcessor(PaymentHandlerRegistry())
        with pytest.raises(UnsupportedHandlerError):
            asyncio.run(processor.process_payment(make_instrument()))

    def test_context_fields_are_forwarded(self):
        captured: dict = {}

        class CapturingHandler(PaymentHandler):
            handler_id = "capturing"

            async def process(self, context: PaymentContext) -> PaymentResult:
                captured["ctx"] = context
                return PaymentResult(status=PaymentStatus.APPROVED)

        registry = PaymentHandlerRegistry()
        registry.register(CapturingHandler())
        processor = PaymentProcessor(registry)
        asyncio.run(
            processor.process_payment(
                make_instrument("capturing"),
                {"signal": "low_risk"},
                checkout_id="chk_1",
                amount=1250,
                currency="EUR",
                buyer_email="buyer@example.com",
            )
        )
        ctx = captured["ctx"]
        assert ctx.checkout_id == "chk_1"
        assert ctx.amount == 1250
        assert ctx.currency == "EUR"
        assert ctx.buyer_email == "buyer@example.com"
        assert ctx.risk_signals == {"signal": "low_risk"}
