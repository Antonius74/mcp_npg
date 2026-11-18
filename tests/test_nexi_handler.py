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

"""Unit tests for NexiHandler (phase 5)."""

import asyncio

import pytest
from ucp_sdk.models.schemas.shopping.types.payment_instrument import (
    PaymentInstrument,
)

from merchant_mcp.payments.exceptions import PaymentValidationError
from merchant_mcp.payments.handlers.nexi import NexiHandler
from merchant_mcp.payments.models import (
    PaymentContext,
    PaymentResult,
    PaymentStatus,
)
from merchant_mcp.payments.psp.base import PspGateway

CONTRACT_ID = "C2834987"
CIT_CONTRACT_ID = "mondokartcit001"
HOSTED_PAGE = "https://hosted.example/pay/session-abc"


class FakeMitGateway(PspGateway):
    def __init__(self):
        self.calls = []

    async def pay_with_google_pay(self, context, googlepay_payment_data):
        raise AssertionError("google pay path must not be used by NexiHandler")

    async def pay_with_mit(self, context, contract_id):
        self.calls.append((context, contract_id))
        return PaymentResult(
            status=PaymentStatus.APPROVED, psp_operation_id="op_mit"
        )


class FakeContractGateway(FakeMitGateway):
    """Records which of the two contract methods the handler picked."""

    def __init__(self):
        super().__init__()
        self.cit_calls = []

    async def pay_with_cit(self, context, contract_id):
        self.cit_calls.append((context, contract_id))
        return PaymentResult(
            status=PaymentStatus.REQUIRES_REDIRECT, redirect_url=HOSTED_PAGE
        )


def make_instrument(credential: dict | None) -> PaymentInstrument:
    body = {
        "id": "pm_mit_1",
        "handler_id": "nexi",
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


def process(handler: NexiHandler, credential: dict | None):
    return asyncio.run(handler.process(make_context(credential)))


class TestNexiHandler:
    def test_contract_token_is_passed_to_gateway(self):
        gateway = FakeMitGateway()
        handler = NexiHandler(gateway)
        result = process(
            handler, {"type": "nexi_contract", "token": CONTRACT_ID}
        )
        assert result.approved
        _, contract_id = gateway.calls[0]
        assert contract_id == CONTRACT_ID

    def test_missing_credential_raises(self):
        handler = NexiHandler(FakeMitGateway())
        with pytest.raises(PaymentValidationError):
            process(handler, None)

    def test_wrong_credential_type_raises(self):
        handler = NexiHandler(FakeMitGateway())
        with pytest.raises(PaymentValidationError):
            process(handler, {"type": "token", "token": CONTRACT_ID})

    def test_empty_token_raises(self):
        handler = NexiHandler(FakeMitGateway())
        with pytest.raises(PaymentValidationError):
            process(handler, {"type": "nexi_contract", "token": "  "})

    def test_no_token_never_charges_a_fallback_contract(self):
        # The contractId comes only from the instrument: without a credential
        # no charge may hit an arbitrary contract.
        gateway = FakeMitGateway()
        handler = NexiHandler(gateway)
        with pytest.raises(PaymentValidationError):
            process(handler, None)
        assert gateway.calls == []

    def test_cit_credential_goes_to_pay_with_cit(self):
        gateway = FakeContractGateway()
        handler = NexiHandler(gateway)
        result = process(
            handler, {"type": "nexi_contract_cit", "token": CIT_CONTRACT_ID}
        )
        assert result.status is PaymentStatus.REQUIRES_REDIRECT
        assert result.redirect_url == HOSTED_PAGE
        assert gateway.cit_calls[0][1] == CIT_CONTRACT_ID
        # The merchant-initiated path must not be touched by a CIT card.
        assert gateway.calls == []

    def test_mit_credential_still_goes_to_pay_with_mit(self):
        gateway = FakeContractGateway()
        handler = NexiHandler(gateway)
        result = process(
            handler, {"type": "nexi_contract", "token": CONTRACT_ID}
        )
        assert result.approved
        assert gateway.calls[0][1] == CONTRACT_ID
        assert gateway.cit_calls == []

    def test_cit_credential_type_is_matched_exactly_not_by_prefix(self):
        # "nexi_contract_cit" starts with "nexi_contract": a prefix match
        # would silently charge every CIT card as merchant-initiated.
        gateway = FakeContractGateway()
        handler = NexiHandler(gateway)
        process(handler, {"type": "nexi_contract_cit", "token": CIT_CONTRACT_ID})
        assert gateway.calls == []
        assert len(gateway.cit_calls) == 1

    def test_cit_credential_type_is_case_insensitive(self):
        gateway = FakeContractGateway()
        handler = NexiHandler(gateway)
        process(handler, {"type": "NEXI_CONTRACT_CIT", "token": CIT_CONTRACT_ID})
        assert len(gateway.cit_calls) == 1

    def test_unknown_credential_type_raises_and_charges_nothing(self):
        gateway = FakeContractGateway()
        handler = NexiHandler(gateway)
        with pytest.raises(PaymentValidationError):
            process(handler, {"type": "nexi_contract_xyz", "token": CONTRACT_ID})
        assert gateway.calls == []
        assert gateway.cit_calls == []

    def test_empty_token_raises_on_the_cit_path_too(self):
        gateway = FakeContractGateway()
        handler = NexiHandler(gateway)
        with pytest.raises(PaymentValidationError):
            process(handler, {"type": "nexi_contract_cit", "token": "  "})
        assert gateway.cit_calls == []

    def test_handler_id_override(self):
        handler = NexiHandler(FakeMitGateway(), handler_id="custom_mit")
        assert handler.handler_id == "custom_mit"
        assert handler.supports("custom_mit")


def test_base_gateway_pay_with_mit_not_implemented_by_default():
    class MinimalGateway(PspGateway):
        async def pay_with_google_pay(self, context, googlepay_payment_data):
            return PaymentResult(status=PaymentStatus.APPROVED)

    with pytest.raises(NotImplementedError):
        asyncio.run(MinimalGateway().pay_with_mit(make_context(None), "C1"))


def test_base_gateway_pay_with_cit_not_implemented_by_default():
    class MinimalGateway(PspGateway):
        async def pay_with_google_pay(self, context, googlepay_payment_data):
            return PaymentResult(status=PaymentStatus.APPROVED)

    with pytest.raises(NotImplementedError):
        asyncio.run(MinimalGateway().pay_with_cit(make_context(None), "C1"))


def test_cit_credential_on_a_gateway_without_cit_support_fails_loudly():
    # A PSP that does not implement CIT must refuse, never fall back to the
    # merchant-initiated endpoint.
    handler = NexiHandler(FakeMitGateway())
    with pytest.raises(NotImplementedError):
        process(handler, {"type": "nexi_contract_cit", "token": CIT_CONTRACT_ID})
