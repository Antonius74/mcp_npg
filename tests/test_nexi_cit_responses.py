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

"""Unit tests for the Nexi hosted payment page response parser.

The 200 body carries exactly two fields, 'hostedPage' and 'securityToken'.
Both values below are placeholders: only the field names and shape follow
the response observed on the Nexi staging environment.
"""

import pytest

from merchant_mcp.payments.exceptions import (
    PaymentDeclinedError,
    PspUpstreamError,
)
from merchant_mcp.payments.models import PaymentStatus
from merchant_mcp.payments.psp.nexi.client import NexiResponse
from merchant_mcp.payments.psp.nexi.responses import (
    parse_hpp_response,
    parse_order_status_response,
)


def resp(status: int, data: dict) -> NexiResponse:
    return NexiResponse(status_code=status, data=data)


HOSTED_PAGE = "https://hosted.example/pay/session-abc"
CREATED_BODY = {
    "hostedPage": HOSTED_PAGE,
    "securityToken": "00000000000000000000000000000000",
}


class TestParseHppResponse:
    def test_hosted_page_requires_redirect(self):
        result = parse_hpp_response(resp(200, CREATED_BODY))
        assert result.status is PaymentStatus.REQUIRES_REDIRECT
        assert result.redirect_url == HOSTED_PAGE

    def test_is_never_an_approval(self):
        # The hosted page only starts the authentication; the order must not
        # be placed on the strength of this response.
        result = parse_hpp_response(resp(200, CREATED_BODY))
        assert not result.approved

    def test_security_token_survives_in_raw_response(self):
        result = parse_hpp_response(resp(200, CREATED_BODY))
        assert result.raw_response == CREATED_BODY
        assert result.raw_response["securityToken"] == (
            "00000000000000000000000000000000"
        )

    def test_hosted_page_is_trimmed(self):
        body = {"hostedPage": f"  {HOSTED_PAGE}  "}
        assert parse_hpp_response(resp(200, body)).redirect_url == HOSTED_PAGE

    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"hostedPage": ""},
            {"hostedPage": "   "},
            {"hostedPage": None},
            {"securityToken": "t"},
        ],
    )
    def test_missing_hosted_page_fails_closed(self, body):
        with pytest.raises(PspUpstreamError) as excinfo:
            parse_hpp_response(resp(200, body))
        assert excinfo.value.status_code == 502

    def test_operation_envelope_is_not_accepted(self):
        # /orders/hpp does not authorize inline. A body shaped like the MIT
        # response means something unexpected happened, not an approval.
        body = {"operation": {"operationId": "op_1", "operationResult": "EXECUTED"}}
        with pytest.raises(PspUpstreamError):
            parse_hpp_response(resp(200, body))

    def test_error_payload_on_200_fails_closed(self):
        body = {
            "hostedPage": HOSTED_PAGE,
            "errors": [{"code": "PS0057", "description": "Unauthorized"}],
        }
        with pytest.raises(PspUpstreamError) as excinfo:
            parse_hpp_response(resp(200, body))
        assert excinfo.value.status_code == 502
        assert "PS0057" in excinfo.value.message

    def test_http_error_raises_upstream(self):
        body = {"errors": [{"code": "GW0001", "description": "Invalid contract"}]}
        with pytest.raises(PspUpstreamError) as excinfo:
            parse_hpp_response(resp(400, body))
        assert excinfo.value.status_code == 400
        assert "GW0001" in excinfo.value.message

    def test_empty_body_401_raises_upstream(self):
        with pytest.raises(PspUpstreamError) as excinfo:
            parse_hpp_response(resp(401, {"raw_response": ""}))
        assert excinfo.value.status_code == 401


def _order_status(operation_result: str, **operation_overrides) -> dict:
    """A GET /orders/{orderId} body in the shape captured from staging.

    Field names, nesting and values follow the bodies observed on the Nexi
    staging environment; only the noise (card metadata, rrn, schemaTID) is
    left out. additionalData is empty exactly as Nexi returns it while the
    operation is still PENDING.
    """
    settled = operation_result in {"EXECUTED", "AUTHORIZED"}
    operation = {
        "additionalData": {"status": operation_result} if settled else {},
        "cancelledOperationId": "",
        "channel": "BACKOFFICE",
        "operationAmount": "100",
        "operationCurrency": "EUR",
        "operationId": "858232368012962539",
        "operationResult": operation_result,
        "operationTime": "2026-09-10 12:59:00.997",
        "operationType": "AUTHORIZATION",
        "orderId": "ucpcit202609101",
        "paymentCircuit": "VISA",
        "paymentInstrumentInfo": "***4242",
        "paymentMethod": "CARD",
        "warnings": [],
    }
    operation.update(operation_overrides)
    return {
        "operations": [operation],
        "orderStatus": {
            "authorizedAmount": "100" if settled else "0",
            "capturedAmount": "100" if settled else "0",
            "lastOperationTime": operation["operationTime"],
            "lastOperationType": "AUTHORIZATION",
            "order": {"orderId": "ucpcit202609101", "amount": "100"},
        },
    }


class TestParseOrderStatusResponse:
    def test_executed_is_approved(self):
        result = parse_order_status_response(resp(200, _order_status("EXECUTED")))
        assert result.status is PaymentStatus.APPROVED
        assert result.psp_operation_id == "858232368012962539"

    def test_authorized_is_approved(self):
        assert parse_order_status_response(
            resp(200, _order_status("AUTHORIZED"))
        ).approved

    def test_pending_is_pending_and_not_approved(self):
        # The operation exists from the moment the order is created, with an
        # EMPTY additionalData. A parser reading additionalData would blow up
        # here, on the most common state of all.
        result = parse_order_status_response(resp(200, _order_status("PENDING")))
        assert result.status is PaymentStatus.PENDING
        assert not result.approved

    def test_pending_message_does_not_promise_a_notification(self):
        # nothing serves notificationUrl: PENDING means "read me again".
        result = parse_order_status_response(resp(200, _order_status("PENDING")))
        assert "notification" not in result.message.lower()

    @pytest.mark.parametrize(
        "operation_result", ["THREEDS_FAILED", "DECLINED", "CANCELED", "VOIDED"]
    )
    def test_refusals_raise(self, operation_result):
        with pytest.raises(PaymentDeclinedError):
            parse_order_status_response(resp(200, _order_status(operation_result)))

    def test_the_post_shape_is_not_accepted(self):
        # 'operation' (singular) is what the POST endpoints return. Reading it
        # here would mean the caller hit the wrong endpoint.
        body = {"operation": {"operationId": "op", "operationResult": "EXECUTED"}}
        with pytest.raises(PspUpstreamError):
            parse_order_status_response(resp(200, body))

    @pytest.mark.parametrize("body", [{}, {"operations": {}}, {"operations": []}])
    def test_missing_or_empty_operations_fail_closed(self, body):
        with pytest.raises(PspUpstreamError) as excinfo:
            parse_order_status_response(resp(200, body))
        assert excinfo.value.status_code == 502

    def test_unknown_result_fails_closed(self):
        with pytest.raises(PspUpstreamError):
            parse_order_status_response(resp(200, _order_status("THREEDS_VALIDATED")))

    def test_cancelled_operation_is_ignored(self):
        body = _order_status("EXECUTED")
        body["operations"][0]["cancelledOperationId"] = "111"
        with pytest.raises(PspUpstreamError):
            parse_order_status_response(resp(200, body))

    def test_capture_operation_does_not_hide_the_authorization(self):
        # With captureType EXPLICIT a second operation appears next to the
        # authorization; operations[0] would then be the wrong one to read.
        body = _order_status("EXECUTED")
        body["operations"].insert(
            0,
            {
                "operationId": "cap_1",
                "operationType": "CAPTURE",
                "operationResult": "EXECUTED",
                "operationTime": "2026-09-10 13:10:00.000",
                "cancelledOperationId": "",
            },
        )
        result = parse_order_status_response(resp(200, body))
        assert result.psp_operation_id == "858232368012962539"

    def test_latest_authorization_wins(self):
        body = _order_status("PENDING")
        body["operations"].append(
            {
                "operationId": "later",
                "operationType": "AUTHORIZATION",
                "operationResult": "EXECUTED",
                "operationTime": "2026-09-10 15:00:56.996",
                "cancelledOperationId": "",
            }
        )
        result = parse_order_status_response(resp(200, body))
        assert result.approved
        assert result.psp_operation_id == "later"

    def test_http_error_raises_upstream(self):
        with pytest.raises(PspUpstreamError) as excinfo:
            parse_order_status_response(
                resp(404, {"errors": [{"code": "GW0003", "description": "Not found"}]})
            )
        assert excinfo.value.status_code == 404
