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

"""Unit tests for the Nexi response parsers."""

import pytest

from merchant_mcp.payments.exceptions import (
    PaymentDeclinedError,
    PspUpstreamError,
)
from merchant_mcp.payments.models import PaymentStatus
from merchant_mcp.payments.psp.nexi.client import NexiResponse
from merchant_mcp.payments.psp.nexi.responses import (
    is_auth_error,
    nexi_error_code,
    nexi_error_summary,
    parse_googlepay_response,
)


def resp(status: int, data: dict) -> NexiResponse:
    return NexiResponse(status_code=status, data=data)


APPROVED_BODY = {
    "operation": {
        "operationId": "3470744",
        "operationResult": "EXECUTED",
        "paymentCircuit": "VISA",
        "paymentInstrumentInfo": "***4242",
    }
}


class TestParseGooglepayResponse:
    def test_approved_returns_result_with_operation_id(self):
        result = parse_googlepay_response(resp(200, APPROVED_BODY))
        assert result.status is PaymentStatus.APPROVED
        assert result.psp_operation_id == "3470744"
        assert result.raw_response == APPROVED_BODY

    def test_authorized_is_approved(self):
        body = {"operation": {"operationId": "op_a", "operationResult": "AUTHORIZED"}}
        result = parse_googlepay_response(resp(200, body))
        assert result.approved

    def test_pending_is_not_approved(self):
        body = {"operation": {"operationId": "op_p", "operationResult": "PENDING"}}
        result = parse_googlepay_response(resp(200, body))
        assert result.status is PaymentStatus.PENDING
        assert not result.approved
        assert result.psp_operation_id == "op_p"

    def test_missing_operation_result_fails_closed(self):
        # An empty operationResult must never be silently approved.
        body = {"operation": {"operationId": "op_9"}}
        with pytest.raises(PspUpstreamError) as excinfo:
            parse_googlepay_response(resp(200, body))
        assert excinfo.value.status_code == 502

    def test_top_level_operation_fields_are_supported(self):
        body = {"operationId": "op_top", "operationResult": "EXECUTED"}
        result = parse_googlepay_response(resp(200, body))
        assert result.approved
        assert result.psp_operation_id == "op_top"

    def test_successful_200_without_operation_is_tolerated_for_google_pay(self):
        body = {"result": "OK", "warnings": [{"code": "demo"}]}
        result = parse_googlepay_response(resp(200, body))
        assert result.approved
        assert result.psp_operation_id is None

    def test_threeds_validated_fails_closed(self):
        # 3DS authentication outcome, not a financial approval on its own.
        body = {"operation": {"operationId": "op_t", "operationResult": "THREEDS_VALIDATED"}}
        with pytest.raises(PspUpstreamError):
            parse_googlepay_response(resp(200, body))

    def test_unknown_result_fails_closed(self):
        body = {"operation": {"operationId": "op_u", "operationResult": "SOMETHING_NEW"}}
        with pytest.raises(PspUpstreamError):
            parse_googlepay_response(resp(200, body))

    @pytest.mark.parametrize(
        "operation_result",
        ["DECLINED", "DENIED_BY_RISK", "THREEDS_FAILED", "REFUNDED", "declined"],
    )
    def test_declined_results_raise(self, operation_result):
        body = {
            "operation": {
                "operationId": "op_1",
                "operationResult": operation_result,
            }
        }
        with pytest.raises(PaymentDeclinedError):
            parse_googlepay_response(resp(200, body))

    def test_http_error_raises_upstream(self):
        body = {"errors": [{"code": "GW0001", "description": "Invalid token"}]}
        with pytest.raises(PspUpstreamError) as excinfo:
            parse_googlepay_response(resp(400, body))
        assert excinfo.value.status_code == 400
        assert "GW0001" in excinfo.value.message

    def test_empty_body_401_raises_upstream(self):
        # Nexi returns no body on 401: client normalises it to raw_response="".
        with pytest.raises(PspUpstreamError) as excinfo:
            parse_googlepay_response(resp(401, {"raw_response": ""}))
        assert excinfo.value.status_code == 401

    def test_200_with_errors_still_raises_upstream(self):
        body = {"errors": [{"code": "GW0001", "description": "Invalid token"}]}
        with pytest.raises(PspUpstreamError) as excinfo:
            parse_googlepay_response(resp(200, body))
        assert excinfo.value.status_code == 502


class TestErrorClassification:
    def test_is_auth_error_on_status(self):
        assert is_auth_error(resp(401, {}))
        assert is_auth_error(resp(403, {}))
        assert not is_auth_error(resp(400, {}))

    def test_is_auth_error_on_nexi_code(self):
        body = {"errors": [{"code": "PS0057", "description": "denied"}]}
        assert is_auth_error(resp(400, body))

    def test_nexi_error_code_extraction(self):
        assert nexi_error_code({"errors": [{"code": " GW0001 "}]}) == "GW0001"
        assert nexi_error_code({"errors": []}) is None
        assert nexi_error_code("not-a-dict") is None

    def test_nexi_error_summary(self):
        body = {
            "errors": [
                {"code": "GW0001", "description": "Invalid token"},
                {"code": "GW0002"},
            ]
        }
        summary = nexi_error_summary(body)
        assert "GW0001 Invalid token" in summary
        assert "GW0002" in summary
        assert nexi_error_summary({"raw_response": "<html>"}) == "<html>"
