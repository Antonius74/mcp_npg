#!/usr/bin/env python3
"""Self-contained AP2/NPG MCP smoke test; all keys, orders and gateway replies are fake.

Run from ``server/`` with ``uv run python scripts/smoke_ap2.py``. The script
builds an in-process MCP server and replaces the Nexi HTTP client with a fake;
it never opens a port or contacts Nexi.
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

import jwt
from ap2.sdk.generated.checkout_mandate import CheckoutMandate
from ap2.sdk.generated.open_checkout_mandate import OpenCheckoutMandate
from ap2.sdk.generated.open_payment_mandate import AmountRange, OpenPaymentMandate
from ap2.sdk.generated.payment_mandate import PaymentMandate
from ap2.sdk.generated.types.amount import Amount
from ap2.sdk.generated.types.checkout import Checkout, Status
from ap2.sdk.generated.types.item import Item
from ap2.sdk.generated.types.line_item import LineItem
from ap2.sdk.generated.types.merchant import Merchant
from ap2.sdk.generated.types.payment_instrument import PaymentInstrument
from ap2.sdk.generated.types.total import Total
from ap2.sdk.mandate import MandateClient
from ap2.sdk.utils import compute_sha256_b64url
from cryptography.hazmat.primitives.asymmetric import ec
from jwcrypto.jwk import JWK

from npg_mcp_server import ap2_authorization as ap2
from npg_mcp_server.auth import GatewayCredentials, _gateway_credentials
from npg_mcp_server.server import build_server


AUDIENCE = "https://merchant.example/mcp-npg"
MERCHANT_ID = "merchant-smoke-1"
MERCHANT_ISSUER = "https://merchant.example"
PROCESSOR_ISSUER = "https://processor.example"
PAYMENT_INSTRUMENT_ID = "wallet-token-smoke-1"
FAKE_NEXI_API_KEY = "FAKE-KEY-NEVER-SENT-TO-NEXI"


def new_key(kid: str) -> JWK:
    key = JWK.from_pyca(ec.generate_private_key(ec.SECP256R1()))
    key.kid = kid
    return key


def configure(temp_dir: Path) -> dict[str, JWK]:
    """Generate ephemeral trust/signing keys and set every server variable."""
    checkout_key = new_key("merchant-checkout-smoke")
    mandate_key = new_key("user-issuer-smoke")
    receipt_key = new_key("processor-receipt-smoke")
    (temp_dir / "receipt-private.pem").write_bytes(
        receipt_key.export_to_pem(private_key=True, password=None)
    )

    environment = {
        "NPG_MCP_HOST": "127.0.0.1",
        "NPG_MCP_PORT": "18082",
        "NPG_MCP_AUTH_TOKEN": "LOCAL-SMOKE-TOKEN-ONLY",
        "LOG_LEVEL": "WARNING",
        "NPG_ENABLE_PCI_TOOLS": "true",
        "NPG_ENABLE_LEGACY_CONTRACT_CHARGES": "false",
        "NPG_ENABLE_AP2_TOOLS": "true",
        "NPG_AP2_REQUIRED": "true",
        "NPG_AP2_AUDIENCE": AUDIENCE,
        "NPG_AP2_MERCHANT_ID": MERCHANT_ID,
        "NPG_AP2_MERCHANT_ISSUER": MERCHANT_ISSUER,
        "NPG_AP2_PROCESSOR_ISSUER": PROCESSOR_ISSUER,
        "NPG_AP2_RECEIPT_KID": "processor-receipt-smoke",
        "NPG_AP2_RECEIPT_PRIVATE_KEY_FILE": str(temp_dir / "receipt-private.pem"),
        "NPG_AP2_MERCHANT_CHECKOUT_KEYS_JSON": json.dumps(
            {"merchant-checkout-smoke": json.loads(checkout_key.export_public())}
        ),
        "NPG_AP2_TRUSTED_MANDATE_ISSUER_KEYS_JSON": json.dumps(
            {
                "user-issuer-smoke": {
                    "jwk": json.loads(mandate_key.export_public()),
                }
            }
        ),
        "NPG_AP2_DATABASE_PATH": str(temp_dir / "ap2.sqlite3"),
    }
    os.environ.update(environment)
    return {
        "checkout": checkout_key,
        "mandate": mandate_key,
        "receipt": receipt_key,
        "agent": new_key("agent-holder-smoke"),
    }


def signed_checkout(checkout_key: JWK, order_id: str, checkout_id: str) -> tuple[str, str]:
    now = int(time.time())
    checkout = Checkout(
        id=checkout_id,
        merchant=Merchant(id=MERCHANT_ID, name="Smoke Merchant"),
        line_items=[
            LineItem(
                id="line-1",
                item=Item(id="sku-smoke", title="Synthetic product", price=1250),
                quantity=1,
                totals=[Total(type="total", amount=1250)],
            )
        ],
        status=Status.ready_for_complete,
        currency="EUR",
        totals=[Total(type="subtotal", amount=1250), Total(type="total", amount=1250)],
        links=[],
    )
    token = jwt.encode(
        {
            **checkout.model_dump(mode="json"),
            "iss": MERCHANT_ISSUER,
            "aud": AUDIENCE,
            "iat": now,
            "exp": now + 600,
            "jti": str(uuid.uuid4()),
            # Merchant extension enforced by this Nexi adapter.
            "npg_order_id": order_id,
        },
        checkout_key.export_to_pem(private_key=True, password=None),
        algorithm="ES256",
        headers={"kid": "merchant-checkout-smoke"},
    )
    return token, compute_sha256_b64url(token)


def direct_mandates(checkout_jwt: str, checkout_hash: str, mandate_key: JWK) -> tuple[str, str]:
    now = int(time.time())
    client = MandateClient()
    checkout_mandate = client.create(
        payloads=[CheckoutMandate(
            checkout_jwt=checkout_jwt,
            checkout_hash=checkout_hash,
            iat=now,
            exp=now + 300,
        )],
        issuer_key=mandate_key,
    )
    payment_mandate = client.create(
        payloads=[PaymentMandate(
            transaction_id=checkout_hash,
            payee=Merchant(id=MERCHANT_ID, name="Smoke Merchant"),
            payment_amount=Amount(amount=1250, currency="EUR"),
            payment_instrument=PaymentInstrument(id=PAYMENT_INSTRUMENT_ID, type="card"),
            iat=now,
            exp=now + 300,
        )],
        issuer_key=mandate_key,
    )
    return checkout_mandate, payment_mandate


def delegated_mandates(
    checkout_jwt: str,
    checkout_hash: str,
    challenge: dict[str, Any],
    mandate_key: JWK,
    agent_key: JWK,
    amount_limit: int = 1500,
) -> tuple[str, str]:
    client = MandateClient()
    now = int(time.time())
    cnf = {"jwk": json.loads(agent_key.export_public())}
    open_checkout = client.create(
        payloads=[OpenCheckoutMandate(constraints=[], cnf=cnf, iat=now, exp=now + 600)],
        issuer_key=mandate_key,
    )
    presented_checkout = client.present(
        holder_key=agent_key,
        mandate_token=open_checkout,
        payloads=[CheckoutMandate(
            checkout_jwt=checkout_jwt,
            checkout_hash=checkout_hash,
            iat=now,
            exp=now + 300,
        )],
        aud=challenge["audience"],
        nonce=challenge["nonce"],
    )
    open_payment = client.create(
        payloads=[OpenPaymentMandate(
            constraints=[AmountRange(currency="EUR", max=amount_limit)],
            cnf=cnf,
            iat=now,
            exp=now + 600,
        )],
        issuer_key=mandate_key,
    )
    presented_payment = client.present(
        holder_key=agent_key,
        mandate_token=open_payment,
        payloads=[PaymentMandate(
            transaction_id=checkout_hash,
            payee=Merchant(id=MERCHANT_ID, name="Smoke Merchant"),
            payment_amount=Amount(amount=1250, currency="EUR"),
            payment_instrument=PaymentInstrument(id=PAYMENT_INSTRUMENT_ID, type="card"),
            iat=now,
            exp=now + 300,
        )],
        aud=challenge["audience"],
        nonce=challenge["nonce"],
    )
    return presented_checkout, presented_payment


class FakeResponse:
    def __init__(self, body: dict[str, Any], status_code: int = 200):
        self._body = body
        self.status_code = status_code
        self.text = json.dumps(body)

    def json(self) -> dict[str, Any]:
        return self._body


class FakeNexiClient:
    """Fake HTTP client. Every POST is captured and answered locally."""

    responses: list[dict[str, Any]] = []
    calls: list[tuple[str, dict[str, Any]]] = []

    def __init__(self, **_kwargs: Any):
        pass

    async def __aenter__(self) -> "FakeNexiClient":
        return self

    async def __aexit__(self, *_args: Any) -> bool:
        return False

    async def post(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append((url, kwargs))
        return FakeResponse(self.responses.pop(0))


async def call_tool(server: Any, name: str, arguments: dict[str, Any]) -> Any:
    """Invoke a registered MCP tool and decode the SDK's text result."""
    result = await server._tool_manager.call_tool(name, arguments, convert_result=True)
    if isinstance(result, dict):
        return result
    if isinstance(result, tuple) and len(result) == 2 and isinstance(result[1], dict):
        return result[1]
    content = getattr(result, "content", result)
    if isinstance(content, list):
        for block in content:
            text = getattr(block, "text", None)
            if text:
                try:
                    return json.loads(text)
                except json.JSONDecodeError:
                    continue
    raise RuntimeError(f"Could not decode MCP result from {name}: {result!r}")


def verify_receipt(token: str, receipt_key: JWK) -> dict[str, Any]:
    public_key = jwt.PyJWK.from_dict(json.loads(receipt_key.export_public())).key
    return jwt.decode(token, public_key, algorithms=["ES256"], options={"verify_aud": False})


async def run(temp_dir: Path) -> None:
    keys = configure(temp_dir)
    server = build_server()
    tool_names = {tool.name for tool in await server.list_tools()}
    required_tools = {
        "npg_ap2_create_challenge",
        "npg_ap2_authorize_payment",
        "npg_ap2_s2s_init",
        "npg_ap2_s2s_pay",
    }
    assert required_tools <= tool_names, f"Missing MCP tools: {required_tools - tool_names}"
    assert "npg_s2s_init" not in tool_names, "Raw S2S must be hidden when AP2 is required"
    print("PASS MCP server catalog and AP2-required policy")

    # Happy path: merchant-signed checkout + human-present/direct mandates.
    checkout_jwt, checkout_hash = signed_checkout(
        keys["checkout"], "ORDER-DIRECT-1", "checkout-direct-1"
    )
    challenge = await call_tool(server, "npg_ap2_create_challenge", {
        "checkout_jwt": checkout_jwt,
        "order_id": "ORDER-DIRECT-1",
        "payment_instrument_id": PAYMENT_INSTRUMENT_ID,
        "environment": "test",
    })
    assert challenge["amount"] == 1250 and challenge["currency"] == "EUR"
    checkout_mandate, payment_mandate = direct_mandates(
        checkout_jwt, checkout_hash, keys["mandate"]
    )
    authorization = await call_tool(server, "npg_ap2_authorize_payment", {
        "challenge_id": challenge["challenge_id"],
        "checkout_jwt": checkout_jwt,
        "checkout_mandate": checkout_mandate,
        "payment_mandate": payment_mandate,
    })
    assert authorization["status"] == "authorized", authorization
    checkout_receipt = verify_receipt(authorization["checkout_receipt_jwt"], keys["receipt"])
    assert checkout_receipt["status"] == "Success"
    print("PASS direct Checkout/Payment Mandate verification and Checkout Receipt")

    # A challenge cannot be consumed twice.
    try:
        await call_tool(server, "npg_ap2_authorize_payment", {
            "challenge_id": challenge["challenge_id"],
            "checkout_jwt": checkout_jwt,
            "checkout_mandate": checkout_mandate,
            "payment_mandate": payment_mandate,
        })
    except Exception as exc:
        assert "already been used" in str(exc), str(exc)
    else:
        raise AssertionError("Replay of a consumed AP2 challenge was accepted")
    print("PASS challenge replay rejection")

    # NPG S2S is exercised through the registered MCP tools using synthetic
    # card data and a fake transport; no DNS/network request reaches Nexi.
    FakeNexiClient.calls = []
    FakeNexiClient.responses = [
        {
            "operation": {"operationId": "FAKE-NPG-OP-1"},
            "threeDSAuthUrl": "https://3ds.example.invalid/challenge",
            "threeDSAuthRequest": "SYNTHETIC-3DS-REQUEST",
        },
        {"operation": {"operationResult": "EXECUTED"}},
    ]
    original_http_client = ap2.httpx.AsyncClient
    ap2.httpx.AsyncClient = FakeNexiClient  # type: ignore[assignment]
    credential_token = _gateway_credentials.set(GatewayCredentials(api_key=FAKE_NEXI_API_KEY))
    try:
        initialized = await call_tool(server, "npg_ap2_s2s_init", {
            "authorization_id": authorization["authorization_id"],
            "pan": "4111111111111111",  # synthetic digits, fake transport only
            "expiry_date": "1229",
            "cvv": "123",
            "capture_type": "IMPLICIT",
        })
        assert initialized["operation_id"] == "FAKE-NPG-OP-1"
        assert initialized["three_ds_required"] is True
        completed = await call_tool(server, "npg_ap2_s2s_pay", {
            "authorization_id": authorization["authorization_id"],
        })
    finally:
        _gateway_credentials.reset(credential_token)
        ap2.httpx.AsyncClient = original_http_client  # type: ignore[assignment]
    assert completed["status"] == "Success", completed
    payment_receipt = verify_receipt(completed["payment_receipt_jwt"], keys["receipt"])
    assert payment_receipt["status"] == "Success"
    assert len(FakeNexiClient.calls) == 2
    assert all(url.startswith("https://xpaysandbox.nexigroup.com/") for url, _ in FakeNexiClient.calls)
    print("PASS AP2-authorized NPG S2S init, 3DS hand-off, pay and Payment Receipt (mocked)")

    # Autonomous flow: both open mandates delegate to an agent key and the
    # terminal presentations are bound to the challenge audience and nonce.
    checkout_jwt, checkout_hash = signed_checkout(
        keys["checkout"], "ORDER-AUTO-1", "checkout-auto-1"
    )
    challenge = await call_tool(server, "npg_ap2_create_challenge", {
        "checkout_jwt": checkout_jwt,
        "order_id": "ORDER-AUTO-1",
        "payment_instrument_id": PAYMENT_INSTRUMENT_ID,
        "environment": "test",
    })
    checkout_presentation, payment_presentation = delegated_mandates(
        checkout_jwt,
        compute_sha256_b64url(checkout_jwt),
        challenge,
        keys["mandate"],
        keys["agent"],
    )
    authorization = await call_tool(server, "npg_ap2_authorize_payment", {
        "challenge_id": challenge["challenge_id"],
        "checkout_jwt": checkout_jwt,
        "checkout_mandate": checkout_presentation,
        "payment_mandate": payment_presentation,
    })
    assert authorization["status"] == "authorized", authorization
    print("PASS autonomous delegated AP2 mandate chain and constraints")

    # Signed mandate with an insufficient open-mandate amount ceiling must be
    # rejected deterministically and produce a signed Payment Receipt error.
    checkout_jwt, checkout_hash = signed_checkout(
        keys["checkout"], "ORDER-LIMIT-1", "checkout-limit-1"
    )
    challenge = await call_tool(server, "npg_ap2_create_challenge", {
        "checkout_jwt": checkout_jwt,
        "order_id": "ORDER-LIMIT-1",
        "payment_instrument_id": PAYMENT_INSTRUMENT_ID,
        "environment": "test",
    })
    checkout_presentation, payment_presentation = delegated_mandates(
        checkout_jwt,
        checkout_hash,
        challenge,
        keys["mandate"],
        keys["agent"],
        amount_limit=500,
    )
    rejected = await call_tool(server, "npg_ap2_authorize_payment", {
        "challenge_id": challenge["challenge_id"],
        "checkout_jwt": checkout_jwt,
        "checkout_mandate": checkout_presentation,
        "payment_mandate": payment_presentation,
    })
    assert rejected["status"] == "rejected", rejected
    error_receipt = verify_receipt(rejected["payment_receipt_jwt"], keys["receipt"])
    assert error_receipt["status"] == "Error"
    print("PASS mandate constraint rejection and signed error receipt")

    # AP2-required mode blocks generic gateway mutations before any HTTP call.
    from npg_mcp_server.npg_gateway import _rest

    try:
        await _rest("test", "POST", "/orders/hpp", body={})
    except ValueError as exc:
        assert "AP2 is required" in str(exc)
    else:
        raise AssertionError("Generic REST mutation was allowed in AP2-required mode")
    print("PASS AP2-required protection for non-AP2 mutations")


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="mcp-npg-ap2-smoke-") as work_dir:
        asyncio.run(run(Path(work_dir)))
    print("\nAP2 smoke test completed successfully. All credentials and gateway responses were synthetic.")


if __name__ == "__main__":
    main()
