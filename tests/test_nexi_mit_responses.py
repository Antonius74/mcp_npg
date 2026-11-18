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

"""Unit tests for the Nexi MIT response parser (phase 3)."""

import pytest

from merchant_mcp.payments.exceptions import (
    PaymentDeclinedError,
    PspUpstreamError,
)
from merchant_mcp.payments.models import PaymentStatus
from merchant_mcp.payments.psp.nexi.client import NexiResponse
from merchant_mcp.payments.psp.nexi.responses import parse_mit_response


def resp(status: int, data: dict) -> NexiResponse:
    return NexiResponse(status_code=status, data=data)


APPROVED_BODY = {
    "operation": {
        "operationId": "3470744",
        "operationResult": "AUTHORIZED",
        "paymentCircuit": "VISA",
        "paymentInstrumentInfo": "***4242",
    }
}


class TestParseMitResponse:
    def test_approved_returns_result_with_operation_id(self):
        result = parse_mit_response(resp(200, APPROVED_BODY))
        assert result.status is PaymentStatus.APPROVED
        assert result.psp_operation_id == "3470744"
        assert result.raw_response == APPROVED_BODY

    def test_executed_is_approved(self):
        body = {"operation": {"operationId": "op_e", "operationResult": "EXECUTED"}}
        result = parse_mit_response(resp(200, body))
        assert result.approved

    def test_pending_is_not_approved(self):
        body = {"operation": {"operationId": "op_p", "operationResult": "PENDING"}}
        result = parse_mit_response(resp(200, body))
        assert result.status is PaymentStatus.PENDING
        assert not result.approved
        assert result.psp_operation_id == "op_p"

    def test_missing_operation_result_fails_closed(self):
        with pytest.raises(PspUpstreamError) as excinfo:
            parse_mit_response(resp(200, {"operation": {"operationId": "op_9"}}))
        assert excinfo.value.status_code == 502

    def test_threeds_validated_fails_closed(self):
        body = {"operation": {"operationId": "op_t", "operationResult": "THREEDS_VALIDATED"}}
        with pytest.raises(PspUpstreamError):
            parse_mit_response(resp(200, body))

    @pytest.mark.parametrize(
        "operation_result",
        ["DECLINED", "DENIED_BY_RISK", "THREEDS_FAILED", "VOIDED", "REFUNDED", "declined"],
    )
    def test_declined_results_raise(self, operation_result):
        body = {"operation": {"operationId": "op_1", "operationResult": operation_result}}
        with pytest.raises(PaymentDeclinedError):
            parse_mit_response(resp(200, body))

    def test_http_error_raises_upstream(self):
        body = {"errors": [{"code": "GW0001", "description": "Invalid contract"}]}
        with pytest.raises(PspUpstreamError) as excinfo:
            parse_mit_response(resp(400, body))
        assert excinfo.value.status_code == 400
        assert "GW0001" in excinfo.value.message

    def test_empty_body_401_raises_upstream(self):
        with pytest.raises(PspUpstreamError) as excinfo:
            parse_mit_response(resp(401, {"raw_response": ""}))
        assert excinfo.value.status_code == 401

    def test_missing_operation_raises_upstream(self):
        with pytest.raises(PspUpstreamError) as excinfo:
            parse_mit_response(resp(200, {"foo": "bar"}))
        assert excinfo.value.status_code == 502
