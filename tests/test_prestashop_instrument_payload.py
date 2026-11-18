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

"""Instrument payload sent to PrestaShop on complete."""

from ucp_sdk.models.schemas.shopping.types.payment_instrument import (
    PaymentInstrument,
)

from merchant_mcp.prestashop_store import _instrument_payload


def make_instrument() -> PaymentInstrument:
    return PaymentInstrument.model_validate(
        {
            "id": "instr_1",
            "type": "card",
            "handler_id": "nexi",
            "brand": "visa",
            "last_digits": "8888",
            "expiry_month": 12,
            "expiry_year": 2026,
            "credential": {
                "type": "nexi_contract",
                "token": "1231234324325",
            },
        }
    )


def test_payload_carries_the_real_instrument():
    payload = _instrument_payload(make_instrument(), "op_42")

    # PrestaShop must see the real handler and card, not a placeholder.
    assert payload["handler_id"] == "nexi"
    assert payload["brand"] == "visa"
    assert payload["last_digits"] == "8888"
    assert payload["credential"]["token"] == "1231234324325"


def test_psp_operation_id_travels_on_the_instrument():
    # The module stores it as the order transaction_id.
    payload = _instrument_payload(make_instrument(), "op_42")

    assert payload["psp_operation_id"] == "op_42"


def test_missing_operation_id_is_omitted():
    payload = _instrument_payload(make_instrument(), None)

    assert "psp_operation_id" not in payload
