"""AP2 mandate verification and receipt tests using synthetic keys and checkout data."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from types import SimpleNamespace

import jwt
import pytest
from ap2.sdk.generated.checkout_mandate import CheckoutMandate
from ap2.sdk.generated.payment_mandate import PaymentMandate
from ap2.sdk.generated.open_checkout_mandate import OpenCheckoutMandate
from ap2.sdk.generated.open_payment_mandate import AmountRange, OpenPaymentMandate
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


@pytest.fixture
def ap2_setup(monkeypatch, tmp_path):
    audience = "https://merchant.example/mcp-npg"
    merchant_id = "merchant-123"
    checkout_signer = JWK.from_pyca(ec.generate_private_key(ec.SECP256R1()))
    mandate_signer = JWK.from_pyca(ec.generate_private_key(ec.SECP256R1()))
    receipt_signer = JWK.from_pyca(ec.generate_private_key(ec.SECP256R1()))
    checkout_signer.kid = "merchant-checkout"
    mandate_signer.kid = "buyer-key"
    receipt_signer.kid = "processor-key"
    pem_path = tmp_path / "receipt.pem"
    pem_path.write_bytes(receipt_signer.export_to_pem(private_key=True, password=None))
    monkeypatch.setenv("NPG_AP2_AUDIENCE", audience)
    monkeypatch.setenv("NPG_AP2_MERCHANT_ID", merchant_id)
    monkeypatch.setenv("NPG_AP2_MERCHANT_ISSUER", "https://merchant.example")
    monkeypatch.setenv("NPG_AP2_PROCESSOR_ISSUER", "https://processor.example")
    monkeypatch.setenv("NPG_AP2_RECEIPT_KID", "processor-key")
    monkeypatch.setenv("NPG_AP2_RECEIPT_PRIVATE_KEY_FILE", str(pem_path))
    monkeypatch.setenv("NPG_AP2_DATABASE_PATH", str(tmp_path / "ap2.sqlite3"))
    monkeypatch.setenv(
        "NPG_AP2_MERCHANT_CHECKOUT_KEYS_JSON",
        json.dumps({"merchant-checkout": json.loads(checkout_signer.export_public())}),
    )
    monkeypatch.setenv(
        "NPG_AP2_TRUSTED_MANDATE_ISSUER_KEYS_JSON",
        json.dumps({
            "buyer-key": {
                "jwk": json.loads(mandate_signer.export_public()),
            }
        }),
    )
    checkout = Checkout(
        id="checkout-1",
        merchant=Merchant(id=merchant_id, name="Example Shop"),
        line_items=[LineItem(
            id="line-1",
            item=Item(id="sku-1", title="Demo item", price=1000),
            quantity=1,
            totals=[Total(type="total", amount=1000)],
        )],
        status=Status.ready_for_complete,
        currency="EUR",
        totals=[Total(type="subtotal", amount=1000), Total(type="total", amount=1000)],
        links=[],
    )
    now = int(time.time())
    checkout_jwt = jwt.encode(
        {
            **checkout.model_dump(mode="json"),
            "iss": "https://merchant.example",
            "aud": audience,
            "iat": now,
            "exp": now + 600,
            "jti": "checkout-jti-1",
            "npg_order_id": "ORDER-123",
        },
        checkout_signer.export_to_pem(private_key=True, password=None),
        algorithm="ES256",
        headers={"kid": "merchant-checkout"},
    )
    checkout_hash = compute_sha256_b64url(checkout_jwt)
    challenge = ap2.create_checkout_challenge(
        checkout_jwt, "ORDER-123", "wallet-token-abc", "test"
    )
    client = MandateClient()
    checkout_mandate = client.create(
        payloads=[CheckoutMandate(
            checkout_jwt=checkout_jwt, checkout_hash=checkout_hash,
            iat=now, exp=now + 300,
        )],
        issuer_key=mandate_signer,
    )
    payment_mandate = client.create(
        payloads=[PaymentMandate(
            transaction_id=checkout_hash,
            payee=Merchant(id=merchant_id, name="Example Shop"),
            payment_amount=Amount(amount=1000, currency="EUR"),
            payment_instrument=PaymentInstrument(id="wallet-token-abc", type="card"),
            iat=now,
            exp=now + 300,
        )],
        issuer_key=mandate_signer,
    )
    return {
        "checkout_jwt": checkout_jwt,
        "checkout_mandate": checkout_mandate,
        "payment_mandate": payment_mandate,
        "challenge": challenge,
        "receipt_public_key": JWK.from_json(receipt_signer.export_public()),
        "checkout_signer": checkout_signer,
        "mandate_signer": mandate_signer,
        "agent_key": JWK.from_pyca(ec.generate_private_key(ec.SECP256R1())),
        "checkout_hash": checkout_hash,
    }


def test_ap2_direct_mandates_are_verified_and_receipts_signed(ap2_setup):
    result = ap2.authorize_checkout_and_payment(
        ap2_setup["challenge"]["challenge_id"],
        ap2_setup["checkout_jwt"],
        ap2_setup["checkout_mandate"],
        ap2_setup["payment_mandate"],
    )
    assert result["status"] == "authorized", result
    assert result["amount"] == 1000
    assert result["currency"] == "EUR"
    checkout_receipt = jwt.decode(
        result["checkout_receipt_jwt"],
        jwt.PyJWK.from_dict(json.loads(ap2_setup["receipt_public_key"].export())).key,
        algorithms=["ES256"],
    )
    assert checkout_receipt["status"] == "Success"
    assert checkout_receipt["reference"] == compute_sha256_b64url(
        MandateClient().get_closed_mandate_jwt(ap2_setup["checkout_mandate"])
    )


def test_ap2_challenge_is_one_time(ap2_setup):
    arguments = (
        ap2_setup["challenge"]["challenge_id"],
        ap2_setup["checkout_jwt"],
        ap2_setup["checkout_mandate"],
        ap2_setup["payment_mandate"],
    )
    first = ap2.authorize_checkout_and_payment(*arguments)
    assert first["status"] == "authorized", first
    with pytest.raises(ap2.AP2Error, match="already been used"):
        ap2.authorize_checkout_and_payment(*arguments)


def test_ap2_challenge_persists_staging_environment(ap2_setup):
    challenge = ap2.create_checkout_challenge(
        ap2_setup["checkout_jwt"], "ORDER-123", "wallet-token-abc", "staging"
    )
    database = sqlite3.connect(ap2.load_ap2_config().database_path)
    try:
        row = database.execute(
            "SELECT environment FROM ap2_transactions WHERE challenge_id=?",
            (challenge["challenge_id"],),
        ).fetchone()
    finally:
        database.close()
    assert row == ("staging",)


def test_ap2_autonomous_delegation_chain_is_verified(ap2_setup):
    client = MandateClient()
    agent_key = ap2_setup["agent_key"]
    cnf = {"jwk": json.loads(agent_key.export_public())}
    challenge = ap2_setup["challenge"]
    now = int(time.time())
    open_checkout = client.create(
        payloads=[OpenCheckoutMandate(constraints=[], cnf=cnf, iat=now, exp=now + 600)],
        issuer_key=ap2_setup["mandate_signer"],
    )
    checkout_presentation = client.present(
        holder_key=agent_key,
        mandate_token=open_checkout,
        payloads=[CheckoutMandate(
            checkout_jwt=ap2_setup["checkout_jwt"],
            checkout_hash=ap2_setup["checkout_hash"],
            iat=now,
            exp=now + 300,
        )],
        aud=challenge["audience"],
        nonce=challenge["nonce"],
    )
    open_payment = client.create(
        payloads=[OpenPaymentMandate(constraints=[], cnf=cnf, iat=now, exp=now + 600)],
        issuer_key=ap2_setup["mandate_signer"],
    )
    payment_presentation = client.present(
        holder_key=agent_key,
        mandate_token=open_payment,
        payloads=[PaymentMandate(
            transaction_id=ap2_setup["checkout_hash"],
            payee=Merchant(id="merchant-123", name="Example Shop"),
            payment_amount=Amount(amount=1000, currency="EUR"),
            payment_instrument=PaymentInstrument(id="wallet-token-abc", type="card"),
            iat=now,
            exp=now + 300,
        )],
        aud=challenge["audience"],
        nonce=challenge["nonce"],
    )
    result = ap2.authorize_checkout_and_payment(
        challenge["challenge_id"],
        ap2_setup["checkout_jwt"],
        checkout_presentation,
        payment_presentation,
    )
    assert result["status"] == "authorized", result


def test_ap2_autonomous_payment_constraint_is_enforced(ap2_setup):
    client = MandateClient()
    agent_key = ap2_setup["agent_key"]
    cnf = {"jwk": json.loads(agent_key.export_public())}
    challenge = ap2_setup["challenge"]
    now = int(time.time())
    open_checkout = client.create(
        payloads=[OpenCheckoutMandate(constraints=[], cnf=cnf, iat=now, exp=now + 600)],
        issuer_key=ap2_setup["mandate_signer"],
    )
    checkout_presentation = client.present(
        holder_key=agent_key,
        mandate_token=open_checkout,
        payloads=[CheckoutMandate(
            checkout_jwt=ap2_setup["checkout_jwt"],
            checkout_hash=ap2_setup["checkout_hash"],
            iat=now,
            exp=now + 300,
        )],
        aud=challenge["audience"],
        nonce=challenge["nonce"],
    )
    open_payment = client.create(
        payloads=[OpenPaymentMandate(
            constraints=[AmountRange(currency="EUR", max=500)],
            cnf=cnf,
            iat=now,
            exp=now + 600,
        )],
        issuer_key=ap2_setup["mandate_signer"],
    )
    payment_presentation = client.present(
        holder_key=agent_key,
        mandate_token=open_payment,
        payloads=[PaymentMandate(
            transaction_id=ap2_setup["checkout_hash"],
            payee=Merchant(id="merchant-123", name="Example Shop"),
            payment_amount=Amount(amount=1000, currency="EUR"),
            payment_instrument=PaymentInstrument(id="wallet-token-abc", type="card"),
            iat=now,
            exp=now + 300,
        )],
        aud=challenge["audience"],
        nonce=challenge["nonce"],
    )
    result = ap2.authorize_checkout_and_payment(
        challenge["challenge_id"],
        ap2_setup["checkout_jwt"],
        checkout_presentation,
        payment_presentation,
    )
    assert result["status"] == "rejected"
    assert "exceeds maximum" in result["reason"]


@pytest.mark.parametrize("mismatch", ["audience", "nonce"])
def test_ap2_autonomous_presentation_rejects_wrong_audience_or_nonce(ap2_setup, mismatch):
    client = MandateClient()
    agent_key = ap2_setup["agent_key"]
    cnf = {"jwk": json.loads(agent_key.export_public())}
    challenge = ap2_setup["challenge"]
    now = int(time.time())
    open_payment = client.create(
        payloads=[OpenPaymentMandate(constraints=[], cnf=cnf, iat=now, exp=now + 600)],
        issuer_key=ap2_setup["mandate_signer"],
    )
    payment = PaymentMandate(
        transaction_id=ap2_setup["checkout_hash"],
        payee=Merchant(id="merchant-123", name="Example Shop"),
        payment_amount=Amount(amount=1000, currency="EUR"),
        payment_instrument=PaymentInstrument(id="wallet-token-abc", type="card"),
        iat=now,
        exp=now + 300,
    )
    payment_presentation = client.present(
        holder_key=agent_key,
        mandate_token=open_payment,
        payloads=[payment],
        aud="https://wrong.example" if mismatch == "audience" else challenge["audience"],
        nonce="wrong-nonce" if mismatch == "nonce" else challenge["nonce"],
    )
    result = ap2.authorize_checkout_and_payment(
        challenge["challenge_id"],
        ap2_setup["checkout_jwt"],
        ap2_setup["checkout_mandate"],
        payment_presentation,
    )
    assert result["status"] == "rejected"


def test_ap2_mismatched_payment_amount_returns_rejection_receipt(ap2_setup):
    # A signed but over-limit mandate remains cryptographically valid and must
    # be rejected against the exact merchant-signed checkout total.
    now = int(time.time())
    bad_mandate = MandateClient().create(
        payloads=[PaymentMandate(
            transaction_id=ap2_setup["checkout_hash"],
            payee=Merchant(id="merchant-123", name="Example Shop"),
            payment_amount=Amount(amount=2000, currency="EUR"),
            payment_instrument=PaymentInstrument(id="wallet-token-abc", type="card"),
            iat=now,
            exp=now + 300,
        )],
        issuer_key=ap2_setup["mandate_signer"],
    )
    result = ap2.authorize_checkout_and_payment(
        ap2_setup["challenge"]["challenge_id"],
        ap2_setup["checkout_jwt"],
        ap2_setup["checkout_mandate"],
        bad_mandate,
    )
    assert result["status"] == "rejected"
    assert result["payment_receipt_jwt"]
    error_receipt = jwt.decode(
        result["payment_receipt_jwt"],
        jwt.PyJWK.from_dict(json.loads(ap2_setup["receipt_public_key"].export())).key,
        algorithms=["ES256"],
    )
    assert error_receipt["status"] == "Error"


def test_expired_checkout_is_rejected_before_challenge(ap2_setup):
    claims = jwt.decode(
        ap2_setup["checkout_jwt"], options={"verify_signature": False}
    )
    claims["iat"] = int(time.time()) - 1200
    claims["exp"] = int(time.time()) - 600
    expired = jwt.encode(
        claims,
        ap2_setup["checkout_signer"].export_to_pem(private_key=True, password=None),
        algorithm="ES256",
        headers={"kid": "merchant-checkout"},
    )
    with pytest.raises(ap2.AP2Error, match="validation failed"):
        ap2.create_checkout_challenge(
            expired, "ORDER-456", "wallet-token-abc"
        )


def test_challenge_order_must_match_signed_checkout_order(ap2_setup):
    with pytest.raises(ap2.AP2Error, match="signed npg_order_id"):
        ap2.create_checkout_challenge(
            ap2_setup["checkout_jwt"], "ORDER-OTHER", "wallet-token-abc"
        )


def test_ap2_tools_are_registered_and_legacy_mutations_are_blocked(ap2_setup, monkeypatch):
    monkeypatch.setenv("NPG_ENABLE_AP2_TOOLS", "true")
    monkeypatch.setenv("NPG_AP2_REQUIRED", "true")
    monkeypatch.setenv("NPG_ENABLE_PCI_TOOLS", "true")
    server = build_server()
    tools = asyncio.run(server.list_tools())
    names = {tool.name for tool in tools}
    assert "npg_ap2_create_challenge" in names
    assert "npg_ap2_authorize_payment" in names
    assert "npg_ap2_s2s_init" in names
    assert "npg_s2s_init" not in names

    async def call_legacy_mutation():
        return await server._tool_manager.call_tool(
            "npg_rest_call",
            {"environment": "test", "method": "POST", "path": "/orders/hpp", "body": {}},
            convert_result=True,
        )

    with pytest.raises(Exception, match="AP2 is required"):
        asyncio.run(call_legacy_mutation())


def test_npg_s2s_lifecycle_is_bound_to_authorization_and_returns_payment_receipt(
    ap2_setup, monkeypatch
):
    async def run_flow():
        await _run_s2s_flow(ap2_setup, monkeypatch)

    asyncio.run(run_flow())


async def _run_s2s_flow(ap2_setup, monkeypatch):
    authorized = ap2.authorize_checkout_and_payment(
        ap2_setup["challenge"]["challenge_id"],
        ap2_setup["checkout_jwt"],
        ap2_setup["checkout_mandate"],
        ap2_setup["payment_mandate"],
    )
    assert authorized["status"] == "authorized"
    monkeypatch.setenv("NPG_ENABLE_PCI_TOOLS", "true")
    calls = []
    responses = [
        {
            "operation": {"operationId": "npg-op-1"},
            "threeDSAuthUrl": "https://3ds.example/challenge",
            "threeDSAuthRequest": "synthetic-3ds-request",
        },
        {"operation": {"operationResult": "EXECUTED"}},
    ]

    class FakeAsyncClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, **kwargs):
            calls.append((url, kwargs))
            return SimpleNamespace(
                status_code=200,
                json=lambda: responses.pop(0),
                text="",
            )

    monkeypatch.setattr(ap2.httpx, "AsyncClient", FakeAsyncClient)
    token = _gateway_credentials.set(GatewayCredentials(api_key="synthetic-test-api-key"))
    try:
        initialized = await ap2.initiate_authorized_s2s(
            authorized["authorization_id"], "4111111111111111", "1229", "123"
        )
        assert initialized["three_ds_required"] is True
        assert initialized["operation_id"] == "npg-op-1"
        assert initialized["three_ds_auth_url"] == "https://3ds.example/challenge"
        assert initialized["three_ds_auth_request"] == "synthetic-3ds-request"
        completed = await ap2.complete_authorized_s2s(authorized["authorization_id"])
    finally:
        _gateway_credentials.reset(token)

    assert completed["status"] == "Success", completed
    assert len(calls) == 2
    assert calls[0][0].endswith("/order/init")
    assert calls[0][1]["headers"]["X-Api-Key"] == "synthetic-test-api-key"
    assert calls[1][0].endswith("/operation/npg-op-1/pay")
    receipt = jwt.decode(
        completed["payment_receipt_jwt"],
        jwt.PyJWK.from_dict(json.loads(ap2_setup["receipt_public_key"].export())).key,
        algorithms=["ES256"],
    )
    assert receipt["status"] == "Success"
    assert receipt["payment_id"] == authorized["authorization_id"]
    db = sqlite3.connect(ap2.load_ap2_config().database_path)
    try:
        persisted = " ".join(str(value) for row in db.execute("SELECT * FROM ap2_transactions") for value in row)
    finally:
        db.close()
    assert "4111111111111111" not in persisted
    assert "1229" not in persisted


def test_npg_error_details_include_safe_errors_without_card_or_key():
    details = ap2._npg_error_details(
        {
            "errors": [{
                "code": "GW0001",
                "description": "Invalid card 4111111111111111 with key api-secret-key",
            }]
        },
        "api-secret-key",
        "4111111111111111",
    )

    assert details.startswith("GW0001:")
    assert "api-secret-key" not in details
    assert "4111111111111111" not in details
    assert "[redacted]" in details
