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

"""Unit tests for NexiGateway, with httpx.MockTransport."""

import asyncio
import json
import logging

import httpx
import pytest
from ucp_sdk.models.schemas.shopping.types.payment_instrument import (
    PaymentInstrument,
)

from merchant_mcp.payments.exceptions import (
    PaymentDeclinedError,
    PspUpstreamError,
)
from merchant_mcp.payments.models import PaymentContext, PaymentStatus
from merchant_mcp.payments.psp.nexi.client import NexiHttpClient
from merchant_mcp.payments.psp.nexi.gateway import NexiGateway
from merchant_mcp.payments.psp.nexi.settings import NexiSettings

GOOGLE_PAY_DATA = {
    "apiVersion": 2,
    "apiVersionMinor": 0,
    "paymentMethodData": {
        "type": "CARD",
        "tokenizationData": {"type": "PAYMENT_GATEWAY", "token": "{}"},
    },
}

APPROVED_BODY = {
    "operation": {"operationId": "op_77", "operationResult": "EXECUTED"}
}
AUTH_ERROR_BODY = {"errors": [{"code": "PS0057", "description": "denied"}]}


def make_context() -> PaymentContext:
    instrument = PaymentInstrument.model_validate(
        {
            "id": "pm_1",
            "handler_id": "google_pay",
            "type": "card",
            "brand": "visa",
            "last_digits": "4242",
        }
    )
    return PaymentContext(
        instrument=instrument,
        checkout_id="chk-1",
        amount=1000,
        currency="EUR",
        buyer_email="buyer@example.com",
    )


def make_gateway(handler, env_overrides=None) -> NexiGateway:
    env = {"NEXI_XPAY_API_KEY": "base-key"}
    env.update(env_overrides or {})
    settings = NexiSettings.from_env(env)
    client = NexiHttpClient(settings, transport=httpx.MockTransport(handler))
    return NexiGateway(settings, client)


def run(coro):
    return asyncio.run(coro)


FALLBACK_ENV = {
    "NEXI_GOOGLEPAY_ENDPOINT": "https://gp.example/orders/googlepay",
    "NEXI_GOOGLEPAY_API_KEY": "gp-key",
    "NEXI_GOOGLEPAY_ENABLE_FALLBACK": "true",
}


class TestNexiGateway:
    def test_happy_path_uses_googlepay_endpoint_and_key(self, caplog):
        calls = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append((str(request.url), request.headers["x-api-key"]))
            body = json.loads(request.content)
            assert body["order"]["amount"] == "1000"
            assert body["googlePayPaymentData"] == {
                **GOOGLE_PAY_DATA,
                "email": "buyer@example.com",
            }
            return httpx.Response(
                200,
                json=APPROVED_BODY,
                headers={"cid": "cid-primary"},
            )

        gateway = make_gateway(handler, FALLBACK_ENV)
        with caplog.at_level(logging.INFO):
            result = run(
                gateway.pay_with_google_pay(make_context(), GOOGLE_PAY_DATA)
            )
        assert result.status is PaymentStatus.APPROVED
        assert result.psp_operation_id == "op_77"
        assert calls == [
            ("https://gp.example/orders/googlepay", "gp-key")
        ]
        assert "primary response" in caplog.text
        assert "approved checkout" in caplog.text
        assert "cid-primary" in caplog.text

    def test_declined_raises(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "operation": {
                        "operationId": "op_1",
                        "operationResult": "DECLINED",
                    }
                },
            )

        gateway = make_gateway(handler)
        with pytest.raises(PaymentDeclinedError):
            run(gateway.pay_with_google_pay(make_context(), GOOGLE_PAY_DATA))

    def test_pending_propagates(self):
        # /orders/googlepay returns the operation envelope; a PENDING result
        # must surface as PaymentStatus.PENDING, never as an approval.
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "operation": {
                        "operationId": "op_pending",
                        "operationResult": "PENDING",
                    }
                },
            )

        gateway = make_gateway(handler)
        result = run(gateway.pay_with_google_pay(make_context(), GOOGLE_PAY_DATA))
        assert result.status is PaymentStatus.PENDING
        assert not result.approved
        assert result.psp_operation_id == "op_pending"

    def test_auth_error_triggers_fallback_and_appends_warning(self, caplog):
        calls = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append((str(request.url), request.headers["x-api-key"]))
            if str(request.url).startswith("https://gp.example"):
                return httpx.Response(
                    401,
                    json=AUTH_ERROR_BODY,
                    headers={"cid": "cid-primary"},
                )
            return httpx.Response(
                200,
                json=APPROVED_BODY,
                headers={"cid": "cid-fallback"},
            )

        gateway = make_gateway(handler, FALLBACK_ENV)
        with caplog.at_level(logging.INFO):
            result = run(
                gateway.pay_with_google_pay(make_context(), GOOGLE_PAY_DATA)
            )
        assert result.approved
        assert len(calls) == 2
        assert calls[0] == ("https://gp.example/orders/googlepay", "gp-key")
        assert calls[1][1] == "base-key"
        assert "xpaysandbox.nexigroup.com" in calls[1][0]
        warnings = result.raw_response["warnings"]
        assert warnings[0]["code"] == "UCP_GOOGLEPAY_FALLBACK_ENDPOINT"
        assert "retrying on" in caplog.text
        assert "fallback succeeded" in caplog.text
        assert "cid-fallback" in caplog.text

    def test_auth_error_without_fallback_raises_upstream(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json=AUTH_ERROR_BODY)

        gateway = make_gateway(
            handler, {**FALLBACK_ENV, "NEXI_GOOGLEPAY_ENABLE_FALLBACK": "false"}
        )
        with pytest.raises(PspUpstreamError) as excinfo:
            run(gateway.pay_with_google_pay(make_context(), GOOGLE_PAY_DATA))
        assert excinfo.value.status_code == 401

    def test_fallback_skipped_when_target_is_identical(self):
        calls = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(str(request.url))
            return httpx.Response(401, json=AUTH_ERROR_BODY)

        gateway = make_gateway(
            handler, {"NEXI_GOOGLEPAY_ENABLE_FALLBACK": "true"}
        )
        with pytest.raises(PspUpstreamError):
            run(gateway.pay_with_google_pay(make_context(), GOOGLE_PAY_DATA))
        assert len(calls) == 1

    def test_both_attempts_failing_reports_both_payloads(self):
        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url).startswith("https://gp.example"):
                return httpx.Response(401, json=AUTH_ERROR_BODY)
            return httpx.Response(
                400, json={"errors": [{"code": "GW0001"}]}
            )

        gateway = make_gateway(handler, FALLBACK_ENV)
        with pytest.raises(PspUpstreamError) as excinfo:
            run(gateway.pay_with_google_pay(make_context(), GOOGLE_PAY_DATA))
        payload = excinfo.value.payload
        assert payload["primaryAttempt"] == AUTH_ERROR_BODY
        assert payload["fallbackAttempt"]["errors"][0]["code"] == "GW0001"

    def test_non_auth_error_does_not_trigger_fallback(self, caplog):
        calls = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(str(request.url))
            return httpx.Response(
                400,
                json={"errors": [{"code": "GW0001"}]},
                headers={"cid": "cid-error"},
            )

        gateway = make_gateway(handler, FALLBACK_ENV)
        with caplog.at_level(logging.INFO):
            with pytest.raises(PspUpstreamError):
                run(gateway.pay_with_google_pay(make_context(), GOOGLE_PAY_DATA))
        assert len(calls) == 1
        assert "upstream error" in caplog.text
        assert "cid-error" in caplog.text


class TestNexiGatewayMit:
    def test_mit_happy_path_posts_to_mit_endpoint_with_idempotency(self, caplog):
        calls = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(
                (
                    str(request.url),
                    request.headers["x-api-key"],
                    request.headers.get("idempotency-key"),
                )
            )
            body = json.loads(request.content)
            assert body["contractId"] == "C2834987"
            assert body["captureType"] == "IMPLICIT"
            assert "paymentSession" not in body
            return httpx.Response(200, json=APPROVED_BODY, headers={"cid": "cid-mit"})

        gateway = make_gateway(handler)
        with caplog.at_level(logging.INFO):
            result = run(gateway.pay_with_mit(make_context(), "C2834987"))
        assert result.status is PaymentStatus.APPROVED
        assert result.psp_operation_id == "op_77"
        url, key, idem = calls[0]
        assert url.endswith("/orders/mit")
        assert key == "base-key"
        assert idem
        assert "MIT approved" in caplog.text
        assert "cid-mit" in caplog.text

    def test_mit_idempotency_key_is_deterministic(self):
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.headers.get("idempotency-key"))
            return httpx.Response(200, json=APPROVED_BODY)

        gateway = make_gateway(handler)
        run(gateway.pay_with_mit(make_context(), "C2834987"))
        run(gateway.pay_with_mit(make_context(), "C2834987"))
        assert seen[0] is not None
        assert seen[0] == seen[1]

    def test_mit_declined_raises(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "operation": {
                        "operationId": "op_1",
                        "operationResult": "DENIED_BY_RISK",
                    }
                },
            )

        gateway = make_gateway(handler)
        with pytest.raises(PaymentDeclinedError):
            run(gateway.pay_with_mit(make_context(), "C2834987"))

    def test_mit_upstream_error_raises(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(400, json={"errors": [{"code": "GW0001"}]})

        gateway = make_gateway(handler)
        with pytest.raises(PspUpstreamError) as excinfo:
            run(gateway.pay_with_mit(make_context(), "C2834987"))
        assert excinfo.value.status_code == 400
