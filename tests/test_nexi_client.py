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

"""Unit tests for NexiHttpClient, using httpx.MockTransport."""

import asyncio
import json

import httpx
import pytest

from merchant_mcp.payments.exceptions import PspUpstreamError
from merchant_mcp.payments.psp.nexi.client import NexiHttpClient
from merchant_mcp.payments.psp.nexi.settings import NexiSettings

SETTINGS = NexiSettings.from_env({"NEXI_XPAY_API_KEY": "default-key"})
URL = "https://xpaysandbox.nexigroup.com/api/test"


def make_client(handler) -> NexiHttpClient:
    return NexiHttpClient(SETTINGS, transport=httpx.MockTransport(handler))


def run(coro):
    return asyncio.run(coro)


class TestNexiHttpClient:
    def test_post_returns_parsed_json_and_cid(self):
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.headers["x-api-key"] == "default-key"
            assert request.headers["content-type"] == "application/json"
            assert "correlation-id" in request.headers
            body = json.loads(request.content)
            assert body == {"order": {"orderId": "ucp1"}}
            return httpx.Response(
                200, json={"operation": {"id": "op_1"}}, headers={"cid": "cid-9"}
            )

        client = make_client(handler)
        response = run(client.post(URL, {"order": {"orderId": "ucp1"}}))
        assert response.ok
        assert response.status_code == 200
        assert response.data == {"operation": {"id": "op_1"}}
        assert response.correlation_id == "cid-9"

    def test_api_key_override_is_used(self):
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.headers["x-api-key"] == "fallback-key"
            return httpx.Response(200, json={})

        client = make_client(handler)
        response = run(client.post(URL, {}, api_key="fallback-key"))
        assert response.ok

    def test_http_error_status_does_not_raise(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(403, json={"errors": [{"code": "PS0057"}]})

        client = make_client(handler)
        response = run(client.post(URL, {}))
        assert not response.ok
        assert response.status_code == 403
        assert response.data["errors"][0]["code"] == "PS0057"

    def test_non_json_body_becomes_raw_response(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(502, text="<html>Bad gateway</html>")

        client = make_client(handler)
        response = run(client.post(URL, {}))
        assert response.data == {"raw_response": "<html>Bad gateway</html>"}

    def test_json_scalar_body_becomes_raw_response(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text='"just-a-string"')

        client = make_client(handler)
        response = run(client.post(URL, {}))
        assert response.data == {"raw_response": '"just-a-string"'}

    def test_transport_failure_raises_psp_upstream_error(self):
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

        client = make_client(handler)
        with pytest.raises(PspUpstreamError) as excinfo:
            run(client.post(URL, {}))
        assert excinfo.value.status_code == 502


    def test_idempotency_key_header_sent_when_provided(self):
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.headers["idempotency-key"] == "idem-123"
            return httpx.Response(200, json={})

        client = make_client(handler)
        response = run(client.post(URL, {}, idempotency_key="idem-123"))
        assert response.ok

    def test_idempotency_key_header_absent_by_default(self):
        def handler(request: httpx.Request) -> httpx.Response:
            assert "idempotency-key" not in request.headers
            return httpx.Response(200, json={})

        client = make_client(handler)
        response = run(client.post(URL, {}))
        assert response.ok
