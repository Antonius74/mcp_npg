"""S2S tool contract tests using a fake Nexi HTTP endpoint only."""

from __future__ import annotations

import importlib
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from mcp import ClientSession
from mcp.server.fastmcp.exceptions import ToolError

from npg_mcp_server.auth import (
    GatewayCredentials,
    MerchantAuthMiddleware,
    _gateway_credentials,
)
from npg_mcp_server.server import build_server

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "client"))
_mcp_runtime = importlib.import_module("mcp_runtime")
ClientCredentials = _mcp_runtime.ClientCredentials
_streamable_client = _mcp_runtime._streamable_client


_RealAsyncClient = httpx.AsyncClient


class FakeResponse:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload
        self.text = ""

    def json(self):
        return self._payload


class FakeAsyncClient:
    response = FakeResponse(200, {"operationId": "OP-TEST-1", "status": "REDIRECT"})
    calls: list[tuple[tuple, dict]] = []

    def __init__(self, **kwargs):
        self.options = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def post(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.response

    async def request(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.response


class S2SToolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"NPG_ENABLE_PCI_TOOLS": "true"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.server = build_server()
        FakeAsyncClient.calls = []
        FakeAsyncClient.response = FakeResponse(
            200, {"operationId": "OP-TEST-1", "status": "REDIRECT"}
        )

    async def invoke(self, name: str, args: dict, *, api_key: str = "DUMMY-KEY"):
        token = _gateway_credentials.set(GatewayCredentials(api_key=api_key))
        try:
            with patch(
                "npg_mcp_server.npg_gateway.httpx.AsyncClient",
                FakeAsyncClient,
            ):
                return await self.server._tool_manager.call_tool(
                    name, args, convert_result=True
                )
        finally:
            _gateway_credentials.reset(token)

    async def test_pci_tools_are_hidden_by_default(self):
        with patch.dict(os.environ, {"NPG_ENABLE_PCI_TOOLS": "false"}):
            server = build_server()
        names = {tool.name for tool in await server.list_tools()}
        self.assertNotIn("npg_s2s_init", names)
        self.assertNotIn("npg_s2s_pay", names)

    async def test_s2s_init_uses_test_endpoint_client_key_and_card_payload(self):
        result = await self.invoke("npg_s2s_init", {
            "environment": "test",
            "order_id": "ORD-TEST-1",
            "amount": "1000",
            "currency": "EUR",
            # Synthetic digits used only with the fake HTTP client above.
            "pan": "123456789012",
            "expiry_date": "1229",
            "cvv": "123",
            "capture_type": "EXPLICIT",
        })
        self.assertIn('"operationId": "OP-TEST-1"', result[0].text)
        args, kwargs = FakeAsyncClient.calls[0]
        self.assertEqual(
            args[0],
            "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v2/svs/order/init",
        )
        self.assertEqual(kwargs["headers"]["X-Api-Key"], "DUMMY-KEY")
        self.assertEqual(kwargs["json"]["card"]["pan"], "123456789012")
        self.assertEqual(kwargs["json"]["paymentSession"]["capture"], "EXPLICIT")

    async def test_s2s_init_uses_production_endpoint_without_optional_cvv(self):
        await self.invoke("npg_s2s_init", {
            "environment": "production",
            "order_id": "ORD-PROD-1",
            "amount": "100",
            "currency": "EUR",
            "pan": "123456789012",
            "expiry_date": "1229",
        })
        args, kwargs = FakeAsyncClient.calls[0]
        self.assertTrue(args[0].startswith("https://xpay.nexigroup.com/"))
        self.assertNotIn("cvv", kwargs["json"]["card"])

    async def test_s2s_init_uses_staging_endpoint(self):
        await self.invoke("npg_s2s_init", {
            "environment": "staging",
            "order_id": "ORD-STAGE-1",
            "amount": "100",
            "currency": "EUR",
            "pan": "123456789012",
            "expiry_date": "1229",
            "cvv": "123",
        })
        args, _kwargs = FakeAsyncClient.calls[0]
        self.assertEqual(
            args[0],
            "https://stg-ta.nexigroup.com/api/phoenix-0.0/psp/api/v2/svs/order/init",
        )

    async def test_rest_call_uses_nexi_staging_v1_base(self):
        await self.invoke("npg_rest_call", {
            "environment": "staging",
            "method": "GET",
            "path": "/orders/ORD-STAGE-1",
        })
        args, _kwargs = FakeAsyncClient.calls[0]
        self.assertEqual(
            args[1],
            "https://stg-ta.nexigroup.com/api/phoenix-0.0/psp/api/v1/orders/ORD-STAGE-1",
        )

    async def test_s2s_pay_uses_operation_endpoint_and_idempotency_key(self):
        await self.invoke("npg_s2s_pay", {
            "environment": "test",
            "operation_id": "OP-TEST-1",
            "idempotency_key": "ORD-TEST-1-PAY-1",
        })
        args, kwargs = FakeAsyncClient.calls[0]
        self.assertTrue(args[0].endswith("/operation/OP-TEST-1/pay"))
        self.assertEqual(kwargs["headers"]["X-Api-Key"], "DUMMY-KEY")
        self.assertEqual(kwargs["headers"]["Idempotency-Key"], "ORD-TEST-1-PAY-1")

    async def test_mcp_client_gateway_header_reaches_gateway_tool(self):
        app = self.server.streamable_http_app()
        protected_app = MerchantAuthMiddleware(app, "SERVICE-TOKEN")
        credentials = ClientCredentials(
            mcp_url="http://localhost:8082/mcp",
            mcp_auth_token="SERVICE-TOKEN",
            gateway_api_key="DUMMY-GATEWAY-KEY",
        )

        def asgi_http_client(headers=None, timeout=None, auth=None):
            return _RealAsyncClient(
                transport=httpx.ASGITransport(app=protected_app),
                headers=headers,
                timeout=timeout,
                auth=auth,
            )

        async with app.router.lifespan_context(app):
            with patch("npg_mcp_server.npg_gateway.httpx.AsyncClient", FakeAsyncClient):
                async with _streamable_client(
                    credentials.mcp_url,
                    credentials.headers(),
                    httpx_client_factory=asgi_http_client,
                    terminate_on_close=False,
                ) as (read, write, _):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        result = await session.call_tool(
                            "npg_s2s_init",
                            {
                                "environment": "test",
                                "order_id": "ORD-TEST-1",
                                "amount": "1000",
                                "currency": "EUR",
                                # Synthetic digits; gateway traffic is mocked.
                                "pan": "123456789012",
                                "expiry_date": "1229",
                                "cvv": "123",
                            },
                        )

        self.assertFalse(result.isError)
        gateway_headers = FakeAsyncClient.calls[0][1]["headers"]
        self.assertEqual(gateway_headers["X-Api-Key"], "DUMMY-GATEWAY-KEY")
        self.assertTrue(FakeAsyncClient.calls[0][0][0].endswith("/order/init"))
        self.assertEqual(
            FakeAsyncClient.calls[0][1]["json"]["order"]["orderId"], "ORD-TEST-1"
        )

    async def test_invalid_card_input_fails_before_gateway_call(self):
        with self.assertRaisesRegex(ToolError, "invalid card number"):
            await self.invoke("npg_s2s_init", {
                "environment": "test",
                "order_id": "ORD-TEST-1",
                "amount": "1000",
                "currency": "EUR",
                "pan": "bad-pan",
                "expiry_date": "1229",
            })
        self.assertEqual(FakeAsyncClient.calls, [])

    async def test_missing_client_gateway_key_fails_before_gateway_call(self):
        with self.assertRaisesRegex(ToolError, "enter the Nexi gateway API key"):
            await self.invoke("npg_s2s_pay", {
                "environment": "test", "operation_id": "OP-TEST-1"
            }, api_key="")
        self.assertEqual(FakeAsyncClient.calls, [])

    async def test_s2s_pay_rejects_unsafe_idempotency_key(self):
        with self.assertRaisesRegex(ToolError, "idempotency_key"):
            await self.invoke("npg_s2s_pay", {
                "environment": "test",
                "operation_id": "OP-TEST-1",
                "idempotency_key": "unsafe key with spaces",
            })
        self.assertEqual(FakeAsyncClient.calls, [])

    async def test_gateway_error_is_returned_without_leaking_card_number(self):
        FakeAsyncClient.response = FakeResponse(
            422, {"message": "declined", "cardNumber": "123456789012"}
        )
        with self.assertRaisesRegex(ToolError, "declined") as error:
            await self.invoke("npg_s2s_pay", {
                "environment": "test", "operation_id": "OP-TEST-1"
            })
        self.assertNotIn("123456789012", str(error.exception))


if __name__ == "__main__":
    unittest.main()
