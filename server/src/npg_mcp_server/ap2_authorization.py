"""AP2 v0.2 mandate verification and NPG S2S orchestration.

The module implements the merchant / merchant-payment-processor side of AP2.
Shopping, checkout creation, trusted-surface consent and payment-credential
issuance remain merchant / credential-provider responsibilities.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import jwt
from ap2.sdk.constraints import (
    MandateContext,
    check_checkout_constraints,
    check_payment_constraints,
)
from ap2.sdk.generated.checkout_mandate import CheckoutMandate
from ap2.sdk.generated.checkout_receipt import CheckoutReceipt
from ap2.sdk.generated.open_checkout_mandate import OpenCheckoutMandate
from ap2.sdk.generated.open_payment_mandate import OpenPaymentMandate
from ap2.sdk.generated.payment_mandate import PaymentMandate
from ap2.sdk.generated.payment_receipt import PaymentReceipt
from ap2.sdk.generated.types.checkout import Checkout, Status
from ap2.sdk.jwt_helper import create_jwt
from ap2.sdk.mandate import MandateClient
from ap2.sdk.sdjwt.common import ParsedToken, parse_token
from ap2.sdk.sdjwt.sd_jwt import verify as verify_sd_jwt
from ap2.sdk.utils import compute_sha256_b64url
from jwcrypto.jwk import JWK
from pydantic import ValidationError

from .auth import current_gateway_credentials


MAX_PRESENTATION_LENGTH = 256_000
CHALLENGE_TTL_SECONDS = 300
SUPPORTED_AP2_CHAIN_LENGTH = 6
SAFE_ORDER_ID = re.compile(r"[A-Za-z0-9_-]{1,27}")
SAFE_CURRENCY = re.compile(r"[A-Z]{3}")


class AP2Error(ValueError):
    """A deterministic AP2 validation or workflow error."""


@dataclass(frozen=True)
class AP2Config:
    audience: str
    merchant_id: str
    merchant_issuer: str
    processor_issuer: str
    merchant_checkout_keys: dict[str, JWK]
    mandate_issuer_keys: dict[str, tuple[JWK, str | None]]
    receipt_key: JWK
    receipt_kid: str
    database_path: str


@dataclass(frozen=True)
class CheckoutContext:
    checkout: Checkout
    checkout_hash: str
    gateway_order_id: str
    amount: int
    currency: str


@dataclass(frozen=True)
class VerifiedAuthorization:
    checkout_reference: str
    payment_reference: str
    checkout: Checkout
    payment: PaymentMandate
    open_checkout_references: tuple[str, ...]
    open_payment_references: tuple[str, ...]


def ap2_enabled() -> bool:
    return os.getenv("NPG_ENABLE_AP2_TOOLS", "false").lower() == "true"


def ap2_required() -> bool:
    return os.getenv("NPG_AP2_REQUIRED", "false").lower() == "true"


def _json_key_map(name: str) -> dict[str, JWK]:
    raw = os.getenv(name, "{}")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AP2Error(f"{name} must contain a JSON object keyed by kid") from exc
    if not isinstance(data, dict):
        raise AP2Error(f"{name} must contain a JSON object keyed by kid")
    result: dict[str, JWK] = {}
    for kid, value in data.items():
        if not isinstance(kid, str) or not kid or not isinstance(value, dict):
            raise AP2Error(f"{name} must map non-empty kid strings to public JWK objects")
        jwk_value = value.get("jwk", value)
        if not isinstance(jwk_value, dict) or "d" in jwk_value:
            raise AP2Error(f"{name}[{kid}] must be a public JWK; private key material is forbidden")
        if jwk_value.get("kty") != "EC" or jwk_value.get("crv") != "P-256":
            raise AP2Error(f"{name}[{kid}] must be an ES256 P-256 public JWK")
        jwk_value = {**jwk_value, "kid": jwk_value.get("kid", kid)}
        try:
            result[kid] = JWK(**jwk_value)
        except Exception as exc:
            raise AP2Error(f"{name}[{kid}] is not a valid public JWK") from exc
    return result


def _mandate_key_map() -> dict[str, tuple[JWK, str | None]]:
    name = "NPG_AP2_TRUSTED_MANDATE_ISSUER_KEYS_JSON"
    try:
        data = json.loads(os.getenv(name, "{}"))
    except json.JSONDecodeError as exc:
        raise AP2Error(f"{name} must contain a JSON object keyed by kid") from exc
    if not isinstance(data, dict):
        raise AP2Error(f"{name} must contain a JSON object keyed by kid")
    result: dict[str, tuple[JWK, str | None]] = {}
    for kid, value in data.items():
        if not isinstance(kid, str) or not kid or not isinstance(value, dict):
            raise AP2Error(f"{name} must map kid strings to key records")
        jwk_value = value.get("jwk")
        issuer = value.get("issuer")
        if not isinstance(jwk_value, dict) or "d" in jwk_value:
            raise AP2Error(f"{name}[{kid}].jwk must be a public JWK")
        if jwk_value.get("kty") != "EC" or jwk_value.get("crv") != "P-256":
            raise AP2Error(f"{name}[{kid}] must be an ES256 P-256 public JWK")
        if issuer is not None and not isinstance(issuer, str):
            raise AP2Error(f"{name}[{kid}].issuer must be a string")
        try:
            key = JWK(**{**jwk_value, "kid": jwk_value.get("kid", kid)})
        except Exception as exc:
            raise AP2Error(f"{name}[{kid}] is not a valid public JWK") from exc
        result[kid] = (key, issuer)
    return result


def load_ap2_config() -> AP2Config:
    """Load and validate all trust and receipt-signing configuration."""
    audience = os.getenv("NPG_AP2_AUDIENCE", "").strip()
    merchant_id = os.getenv("NPG_AP2_MERCHANT_ID", "").strip()
    merchant_issuer = os.getenv("NPG_AP2_MERCHANT_ISSUER", "").strip()
    processor_issuer = os.getenv("NPG_AP2_PROCESSOR_ISSUER", "").strip()
    receipt_kid = os.getenv("NPG_AP2_RECEIPT_KID", "").strip()
    private_key_file = os.getenv("NPG_AP2_RECEIPT_PRIVATE_KEY_FILE", "").strip()
    missing = [
        name
        for name, value in (
            ("NPG_AP2_AUDIENCE", audience),
            ("NPG_AP2_MERCHANT_ID", merchant_id),
            ("NPG_AP2_MERCHANT_ISSUER", merchant_issuer),
            ("NPG_AP2_PROCESSOR_ISSUER", processor_issuer),
            ("NPG_AP2_RECEIPT_KID", receipt_kid),
            ("NPG_AP2_RECEIPT_PRIVATE_KEY_FILE", private_key_file),
        )
        if not value
    ]
    if missing:
        raise AP2Error("AP2 configuration is incomplete: " + ", ".join(missing))
    try:
        receipt_key = JWK.from_pem(Path(private_key_file).read_bytes())
    except Exception as exc:
        raise AP2Error("NPG_AP2_RECEIPT_PRIVATE_KEY_FILE must contain an ES256 private PEM key") from exc
    try:
        receipt_key.export_private()
    except Exception as exc:
        raise AP2Error("AP2 receipt signing key must be an EC private key") from exc
    receipt_public = json.loads(receipt_key.export_public())
    if receipt_public.get("kty") != "EC" or receipt_public.get("crv") != "P-256":
        raise AP2Error("AP2 receipt signing key must be an ES256 P-256 private key")
    checkout_keys = _json_key_map("NPG_AP2_MERCHANT_CHECKOUT_KEYS_JSON")
    mandate_keys = _mandate_key_map()
    if not checkout_keys:
        raise AP2Error("NPG_AP2_MERCHANT_CHECKOUT_KEYS_JSON must contain at least one trusted key")
    if not mandate_keys:
        raise AP2Error("NPG_AP2_TRUSTED_MANDATE_ISSUER_KEYS_JSON must contain at least one trusted key")
    return AP2Config(
        audience=audience,
        merchant_id=merchant_id,
        merchant_issuer=merchant_issuer,
        processor_issuer=processor_issuer,
        merchant_checkout_keys=checkout_keys,
        mandate_issuer_keys=mandate_keys,
        receipt_key=receipt_key,
        receipt_kid=receipt_kid,
        database_path=os.getenv("NPG_AP2_DATABASE_PATH", "/data/ap2.sqlite3"),
    )


def _database(config: AP2Config) -> sqlite3.Connection:
    path = Path(config.database_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA foreign_keys=ON")
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS ap2_transactions (
            challenge_id TEXT PRIMARY KEY,
            nonce TEXT NOT NULL,
            audience TEXT NOT NULL,
            checkout_hash TEXT NOT NULL,
            order_id TEXT NOT NULL,
            payment_instrument_id TEXT NOT NULL,
            environment TEXT NOT NULL DEFAULT 'test',
            amount INTEGER NOT NULL,
            currency TEXT NOT NULL,
            expires_at INTEGER NOT NULL,
            status TEXT NOT NULL,
            checkout_reference TEXT,
            payment_reference TEXT,
            open_checkout_references TEXT NOT NULL DEFAULT '[]',
            open_payment_references TEXT NOT NULL DEFAULT '[]',
            operation_id TEXT,
            three_ds_url TEXT,
            checkout_receipt_jwt TEXT,
            payment_receipt_jwt TEXT,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ap2_used_mandates (
            mandate_reference TEXT PRIMARY KEY,
            challenge_id TEXT NOT NULL,
            used_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ap2_mandate_usage (
            mandate_reference TEXT PRIMARY KEY,
            total_amount INTEGER NOT NULL DEFAULT 0,
            total_uses INTEGER NOT NULL DEFAULT 0,
            last_used_at INTEGER
        );
        CREATE TABLE IF NOT EXISTS ap2_mandate_locks (
            mandate_reference TEXT PRIMARY KEY,
            challenge_id TEXT NOT NULL
        );
        """
    )
    return connection


def _sign_receipt(config: AP2Config, payload: dict[str, Any]) -> str:
    return create_jwt(
        {"alg": "ES256", "kid": config.receipt_kid, "typ": "JWT"},
        payload,
        config.receipt_key,
    )


def _receipt_time() -> int:
    return int(time.time())


def _mandate_reference(token: str) -> str:
    """Return AP2's canonical hash of the closed mandate issuer JWT."""
    if not isinstance(token, str) or not token or len(token) > MAX_PRESENTATION_LENGTH:
        raise AP2Error("AP2 mandate must be a non-empty presentation within size limits")
    try:
        return compute_sha256_b64url(MandateClient().get_closed_mandate_jwt(token))
    except Exception:
        # Error receipts still need to reference a rejected presentation when
        # the token is malformed and no closed JWT can be extracted.
        return compute_sha256_b64url(token)


def _checkout_receipt(
    config: AP2Config,
    reference: str,
    order_id: str,
    status: str = "Success",
    error: str | None = None,
) -> str:
    payload: dict[str, Any] = {
        "status": status,
        "iss": config.merchant_issuer,
        "iat": _receipt_time(),
        "reference": reference,
    }
    if status == "Success":
        payload["order_id"] = order_id
    else:
        payload.update(error="checkout_rejected", error_description=(error or "Checkout mandate rejected")[:512])
    CheckoutReceipt.model_validate(payload)
    return _sign_receipt(config, payload)


def _payment_receipt(
    config: AP2Config,
    reference: str,
    payment_id: str,
    status: str,
    psp_confirmation_id: str = "",
    error: str | None = None,
) -> str:
    payload: dict[str, Any] = {
        "status": status,
        "iss": config.processor_issuer,
        "iat": _receipt_time(),
        "reference": reference,
        "payment_id": payment_id,
    }
    if status == "Success":
        payload["psp_confirmation_id"] = psp_confirmation_id
        payload["network_confirmation_id"] = psp_confirmation_id
    else:
        payload.update(
            error="payment_rejected",
            error_description=(error or "Payment was not completed")[:512],
        )
    PaymentReceipt.model_validate(payload)
    return _sign_receipt(config, payload)


def _merchant_checkout(config: AP2Config, checkout_jwt: str) -> CheckoutContext:
    if not isinstance(checkout_jwt, str) or len(checkout_jwt) > MAX_PRESENTATION_LENGTH:
        raise AP2Error("checkout_jwt is missing or exceeds the AP2 size limit")
    try:
        header = jwt.get_unverified_header(checkout_jwt)
    except jwt.PyJWTError as exc:
        raise AP2Error("checkout_jwt is malformed") from exc
    kid = header.get("kid")
    if header.get("alg") != "ES256" or not isinstance(kid, str):
        raise AP2Error("checkout_jwt must be a merchant ES256 JWT with a configured kid")
    key = config.merchant_checkout_keys.get(kid)
    if key is None:
        raise AP2Error("checkout_jwt kid is not in the configured merchant trust set")
    required_claims = ["iss", "aud", "iat", "exp", "jti"]
    try:
        claims = jwt.decode(
            checkout_jwt,
            jwt.PyJWK.from_dict(json.loads(key.export_public())).key,
            algorithms=["ES256"],
            audience=config.audience,
            issuer=config.merchant_issuer,
            options={"require": required_claims},
            leeway=30,
        )
        checkout = Checkout.model_validate(claims)
    except (jwt.PyJWTError, ValidationError, ValueError) as exc:
        raise AP2Error(f"checkout_jwt signature, issuer, audience, time, or schema validation failed: {exc}") from exc
    if checkout.merchant is None or checkout.merchant.id != config.merchant_id:
        raise AP2Error("checkout merchant does not match NPG_AP2_MERCHANT_ID")
    if checkout.status != Status.ready_for_complete:
        raise AP2Error("checkout status must be ready_for_complete before AP2 payment authorization")
    gateway_order_id = claims.get("npg_order_id")
    if not isinstance(gateway_order_id, str) or not SAFE_ORDER_ID.fullmatch(gateway_order_id):
        raise AP2Error("merchant Checkout JWT must bind a safe NPG order ID in the npg_order_id claim")
    totals = [item for item in checkout.totals if item.type == "total"]
    if len(totals) != 1 or totals[0].amount <= 0:
        raise AP2Error("checkout must contain exactly one positive total")
    if not SAFE_CURRENCY.fullmatch(checkout.currency):
        raise AP2Error("checkout currency must be an ISO 4217 alphabetic code")
    return CheckoutContext(
        checkout=checkout,
        checkout_hash=compute_sha256_b64url(checkout_jwt),
        gateway_order_id=gateway_order_id,
        amount=totals[0].amount,
        currency=checkout.currency,
    )


def _trusted_root(config: AP2Config, token: ParsedToken) -> JWK:
    header = token.header
    kid = header.get("kid")
    if header.get("alg") != "ES256" or not isinstance(kid, str):
        raise AP2Error("AP2 mandate root must use ES256 and include a trusted kid")
    key_record = config.mandate_issuer_keys.get(kid)
    if key_record is None:
        raise AP2Error("AP2 mandate issuer key is not trusted")
    key, expected_issuer = key_record
    token_issuer = token.payload.get("iss")
    if expected_issuer and token_issuer != expected_issuer:
        raise AP2Error("AP2 mandate issuer does not match the trusted key")
    return key


def _token_payloads(token: str, config: AP2Config, audience: str, nonce: str) -> list[dict[str, Any]]:
    if not isinstance(token, str) or not token or len(token) > MAX_PRESENTATION_LENGTH:
        raise AP2Error("AP2 mandate presentation is missing or exceeds the size limit")
    client = MandateClient()
    segments = token.split("~~")
    if len(segments) > SUPPORTED_AP2_CHAIN_LENGTH:
        raise AP2Error(f"AP2 delegation chain exceeds the supported {SUPPORTED_AP2_CHAIN_LENGTH} hops")
    try:
        if len(segments) == 1:
            parsed = parse_token(token)
            root_key = _trusted_root(config, parsed)
            if "aud" in parsed.payload and parsed.payload["aud"] != audience:
                raise AP2Error("direct mandate audience does not match the merchant")
            if "nonce" in parsed.payload and parsed.payload["nonce"] != nonce:
                raise AP2Error("direct mandate nonce does not match this checkout challenge")
            if bool(parsed.payload.get("aud")) != bool(parsed.payload.get("nonce")):
                raise AP2Error("direct mandate must include both audience and nonce or neither")
            # The official AP2 SDK performs SD-JWT signature, disclosure, type
            # and time validation. The issuer key is pinned in merchant config.
            verified = verify_sd_jwt(token, root_key)
            delegate = verified.get("delegate_payload")
            if not isinstance(delegate, list) or len(delegate) != 1 or not isinstance(delegate[0], dict):
                raise AP2Error("AP2 direct mandate must contain exactly one delegate payload")
            return [delegate[0]]

        verified_payloads = client.verify(
            token,
            lambda root: _trusted_root(config, root),
            expected_aud=audience,
            expected_nonce=nonce,
        )
        if not isinstance(verified_payloads, list) or not verified_payloads:
            raise AP2Error("AP2 SDK returned an invalid delegation chain")
        return verified_payloads
    except AP2Error:
        raise
    except Exception as exc:
        raise AP2Error("AP2 mandate signature, presentation, or time verification failed") from exc


def _payload_type(payload: dict[str, Any], expected_vct: str, model: type) -> Any:
    if payload.get("vct") != expected_vct:
        raise AP2Error(f"AP2 mandate vct must be exactly {expected_vct}")
    try:
        return model.model_validate(payload)
    except ValidationError as exc:
        raise AP2Error(f"AP2 mandate schema is invalid: {exc}") from exc


def _checkout_mandate(
    config: AP2Config,
    token: str,
    context: CheckoutContext,
    nonce: str,
) -> tuple[CheckoutMandate, tuple[str, ...]]:
    payloads = _token_payloads(token, config, config.audience, nonce)
    closed = _payload_type(payloads[-1], "mandate.checkout.1", CheckoutMandate)
    if compute_sha256_b64url(closed.checkout_jwt) != context.checkout_hash:
        raise AP2Error("CheckoutMandate checkout_jwt does not bind to this merchant checkout")
    if closed.checkout_hash != context.checkout_hash:
        raise AP2Error("CheckoutMandate checkout_hash does not match the signed checkout")
    checkout = context.checkout
    open_refs: list[str] = []
    if len(payloads) > 1:
        if len(payloads) != len(token.split("~~")):
            raise AP2Error("AP2 checkout mandate chain is malformed")
        for index, payload in enumerate(payloads[:-1]):
            mandate = _payload_type(payload, "mandate.checkout.open.1", OpenCheckoutMandate)
            violations = check_checkout_constraints(mandate, checkout)
            if violations:
                raise AP2Error("CheckoutMandate constraints failed: " + "; ".join(violations))
            open_refs.append(_mandate_reference(token.split("~~")[index]))
    return closed, tuple(open_refs)


def _payment_mandate(
    config: AP2Config,
    token: str,
    context: CheckoutContext,
    nonce: str,
    payment_instrument_id: str,
    open_checkout_references: tuple[str, ...],
    usage: dict[str, MandateContext],
) -> tuple[PaymentMandate, tuple[str, ...]]:
    payloads = _token_payloads(token, config, config.audience, nonce)
    closed = _payload_type(payloads[-1], "mandate.payment.1", PaymentMandate)
    if closed.transaction_id != context.checkout_hash:
        raise AP2Error("PaymentMandate transaction_id does not match the signed checkout")
    if closed.payment_amount.amount != context.amount or closed.payment_amount.currency != context.currency:
        raise AP2Error("PaymentMandate amount and currency must exactly equal the signed checkout total")
    if closed.payee.id != config.merchant_id:
        raise AP2Error("PaymentMandate payee does not match NPG_AP2_MERCHANT_ID")
    if closed.payment_instrument.id != payment_instrument_id:
        raise AP2Error("PaymentMandate payment instrument does not match the trusted checkout session")
    open_refs: list[str] = []
    for index, payload in enumerate(payloads[:-1]):
        mandate = _payload_type(payload, "mandate.payment.open.1", OpenPaymentMandate)
        ref = _mandate_reference(token.split("~~")[index])
        mandate_context = usage.get(ref, MandateContext())
        violations = check_payment_constraints(
            mandate,
            closed,
            open_checkout_hash=(open_checkout_references[0] if open_checkout_references else None),
            mandate_context=mandate_context,
        )
        if violations:
            raise AP2Error("PaymentMandate constraints failed: " + "; ".join(violations))
        open_refs.append(ref)
    return closed, tuple(open_refs)


def create_checkout_challenge(
    checkout_jwt: str,
    order_id: str,
    payment_instrument_id: str,
    environment: str = "test",
) -> dict[str, Any]:
    """Verify a merchant checkout and issue a one-time AP2 nonce challenge."""
    config = load_ap2_config()
    if environment not in {"test", "staging", "production"}:
        raise AP2Error("environment must be 'test', 'staging', or 'production'")
    if not isinstance(order_id, str) or not SAFE_ORDER_ID.fullmatch(order_id):
        raise AP2Error("order_id must be 1-27 safe identifier characters")
    if not isinstance(payment_instrument_id, str) or not payment_instrument_id or len(payment_instrument_id) > 256:
        raise AP2Error("payment_instrument_id is required and must be at most 256 characters")
    context = _merchant_checkout(config, checkout_jwt)
    if order_id != context.gateway_order_id:
        raise AP2Error("order_id does not match the signed npg_order_id checkout claim")
    challenge_id = str(uuid.uuid4())
    nonce = secrets.token_urlsafe(32)
    now = int(time.time())
    expires_at = now + CHALLENGE_TTL_SECONDS
    with _database(config) as connection:
        connection.execute(
            """INSERT INTO ap2_transactions (
                challenge_id, nonce, audience, checkout_hash, order_id,
                payment_instrument_id, environment, amount, currency, expires_at,
                status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'issued', ?, ?)""",
            (
                challenge_id,
                nonce,
                config.audience,
                context.checkout_hash,
                order_id,
                payment_instrument_id,
                environment,
                context.amount,
                context.currency,
                expires_at,
                now,
                now,
            ),
        )
    return {
        "challenge_id": challenge_id,
        "audience": config.audience,
        "nonce": nonce,
        "order_id": order_id,
        "checkout_hash": context.checkout_hash,
        "amount": context.amount,
        "currency": context.currency,
        "expires_at": expires_at,
        "expires_in_seconds": CHALLENGE_TTL_SECONDS,
    }


def authorize_checkout_and_payment(
    challenge_id: str,
    checkout_jwt: str,
    checkout_mandate: str,
    payment_mandate: str,
) -> dict[str, Any]:
    """Verify AP2 mandates, reserve their usage, and issue signed receipts."""
    config = load_ap2_config()
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", challenge_id):
        raise AP2Error("challenge_id must be a UUID")
    checkout_ref = _mandate_reference(checkout_mandate)
    payment_ref = _mandate_reference(payment_mandate)
    now = int(time.time())
    with _database(config) as connection:
        row = connection.execute(
            "SELECT * FROM ap2_transactions WHERE challenge_id = ?", (challenge_id,)
        ).fetchone()
    if row is None:
        raise AP2Error("unknown AP2 checkout challenge")
    if row["status"] != "issued":
        raise AP2Error("AP2 challenge has already been used or rejected")
    if row["expires_at"] <= now:
        with _database(config) as connection:
            connection.execute(
                "UPDATE ap2_transactions SET status='rejected', updated_at=? WHERE challenge_id=? AND status='issued'",
                (now, challenge_id),
            )
        raise AP2Error("AP2 checkout challenge has expired")

    def reject(error: str, checkout_was_verified: bool = False) -> dict[str, Any]:
        checkout_receipt = _checkout_receipt(
            config,
            checkout_ref,
            row["order_id"],
            status="Success" if checkout_was_verified else "Error",
            error=error,
        )
        payment_receipt = _payment_receipt(
            config,
            payment_ref,
            row["order_id"],
            "Error",
            error=error,
        )
        with _database(config) as connection:
            connection.execute(
                """UPDATE ap2_transactions SET status='rejected', checkout_reference=?,
                    payment_reference=?, checkout_receipt_jwt=?, payment_receipt_jwt=?, updated_at=?
                    WHERE challenge_id=? AND status='issued'""",
                (checkout_ref, payment_ref, checkout_receipt, payment_receipt, int(time.time()), challenge_id),
            )
        return {
            "authorization_id": challenge_id,
            "status": "rejected",
            "reason": error[:512],
            "checkout_receipt_jwt": checkout_receipt,
            "payment_receipt_jwt": payment_receipt,
        }

    try:
        context = _merchant_checkout(config, checkout_jwt)
        if context.checkout_hash != row["checkout_hash"]:
            raise AP2Error("checkout_jwt differs from the checkout bound to this challenge")
    except AP2Error as exc:
        return reject(str(exc))

    usage: dict[str, MandateContext] = {}
    with _database(config) as connection:
        for reference, total_amount, total_uses, last_used_at in connection.execute(
            "SELECT mandate_reference, total_amount, total_uses, last_used_at FROM ap2_mandate_usage"
        ):
            usage[reference] = MandateContext(
                total_amount=total_amount,
                total_uses=total_uses,
                last_used_date=last_used_at,
            )
    try:
        _, open_checkout_refs = _checkout_mandate(
            config, checkout_mandate, context, row["nonce"]
        )
    except AP2Error as exc:
        return reject(str(exc))
    try:
        payment_model, open_payment_refs = _payment_mandate(
            config,
            payment_mandate,
            context,
            row["nonce"],
            row["payment_instrument_id"],
            open_checkout_refs,
            usage,
        )
    except AP2Error as exc:
        return reject(str(exc), checkout_was_verified=True)

    checkout_receipt = _checkout_receipt(config, checkout_ref, row["order_id"])
    all_refs = [checkout_ref, payment_ref]
    open_refs = list(dict.fromkeys((*open_checkout_refs, *open_payment_refs)))
    now = int(time.time())
    with _database(config) as connection:
        connection.execute("BEGIN IMMEDIATE")
        current = connection.execute(
            "SELECT status, expires_at FROM ap2_transactions WHERE challenge_id=?", (challenge_id,)
        ).fetchone()
        if current is None or current["status"] != "issued" or current["expires_at"] <= now:
            connection.rollback()
            raise AP2Error("AP2 challenge was consumed concurrently or expired")
        # A mandate reservation is only live while its transaction can still
        # proceed. In particular, an authorized transaction that never began
        # S2S becomes unusable when its five-minute challenge expires. Reclaim
        # those reservations on the next authorization attempt so an abandoned
        # checkout cannot lock an open mandate forever. Keep locks for
        # initiating/initiated/paying operations: Nexi may already have created
        # an operation and releasing those could permit a duplicate payment.
        connection.execute(
            """DELETE FROM ap2_mandate_locks
                WHERE NOT EXISTS (
                    SELECT 1 FROM ap2_transactions AS tx
                    WHERE tx.challenge_id = ap2_mandate_locks.challenge_id
                      AND (
                          (tx.status = 'authorized' AND tx.expires_at > ?)
                          OR tx.status IN ('initiating', 'initiated', 'paying')
                      )
                )""",
            (now,),
        )
        for reference in all_refs:
            if connection.execute(
                "SELECT 1 FROM ap2_used_mandates WHERE mandate_reference=?", (reference,)
            ).fetchone():
                connection.rollback()
                raise AP2Error("AP2 mandate presentation has already been used")
        for reference in open_refs:
            if connection.execute(
                "SELECT 1 FROM ap2_mandate_locks WHERE mandate_reference=?", (reference,)
            ).fetchone():
                connection.rollback()
                raise AP2Error(
                    "This open AP2 mandate is bound to another active authorization/payment. "
                    "Complete or reconcile that payment first to avoid a duplicate charge. "
                    "If the previous authorization never started gateway payment, its reservation "
                    "is released after the five-minute authorization window expires."
                )
        for reference in all_refs:
            connection.execute(
                "INSERT INTO ap2_used_mandates(mandate_reference, challenge_id, used_at) VALUES (?, ?, ?)"
                , (reference, challenge_id, now)
            )
        for reference in open_refs:
            connection.execute(
                "INSERT INTO ap2_mandate_locks(mandate_reference, challenge_id) VALUES (?, ?)"
                , (reference, challenge_id)
            )
        connection.execute(
            """UPDATE ap2_transactions SET status='authorized', checkout_reference=?,
                payment_reference=?, open_checkout_references=?, open_payment_references=?,
                checkout_receipt_jwt=?, updated_at=? WHERE challenge_id=?""",
            (
                checkout_ref,
                payment_ref,
                json.dumps(open_checkout_refs),
                json.dumps(open_payment_refs),
                checkout_receipt,
                now,
                challenge_id,
            ),
        )
        connection.commit()
    return {
        "authorization_id": challenge_id,
        "status": "authorized",
        "order_id": row["order_id"],
        "amount": context.amount,
        "currency": context.currency,
        "payment_instrument_id": payment_model.payment_instrument.id,
        "checkout_receipt_jwt": checkout_receipt,
        "payment_mandate_status": "accepted",
        "next_step": "A trusted merchant backend may submit the mapped payment credential through the configured NPG payment path.",
    }


def _card_payload(pan: str, expiry_date: str, cvv: str) -> dict[str, Any]:
    if not re.fullmatch(r"[0-9]{12,19}", pan) or not re.fullmatch(r"[0-9]{4,5}", expiry_date):
        raise AP2Error("invalid test card number or expiry format")
    if cvv and not re.fullmatch(r"[0-9]{3,4}", cvv):
        raise AP2Error("cvv must contain 3 or 4 digits")
    card: dict[str, Any] = {"pan": pan, "expiryDate": expiry_date}
    if cvv:
        card["cvv"] = cvv
    return card


def _npg_error_details(result: Any, *sensitive_values: str) -> str:
    """Extract Nexi's documented errors[] diagnostics without echoing payment data."""
    if not isinstance(result, dict):
        return ""
    errors = result.get("errors")
    if isinstance(errors, dict):
        errors = [errors]
    if not isinstance(errors, list):
        return ""
    details: list[str] = []
    for error in errors[:5]:
        if not isinstance(error, dict):
            continue
        code = str(error.get("code", "")).strip()
        description = str(error.get("description", "")).strip()
        if code and not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", code):
            code = ""
        for secret in sensitive_values:
            if secret:
                code = code.replace(secret, "[redacted]")
                description = description.replace(secret, "[redacted]")
        description = re.sub(r"[\x00-\x1f\x7f]", " ", description)
        description = re.sub(r"(?<!\d)\d{12,19}(?!\d)", "[card number redacted]", description)
        description = description[:240]
        if code or description:
            details.append(": ".join(part for part in (code, description) if part))
    return "; ".join(details)


async def initiate_authorized_s2s(
    authorization_id: str,
    pan: str,
    expiry_date: str,
    cvv: str = "",
    capture_type: str = "IMPLICIT",
) -> dict[str, Any]:
    """Start an NPG S2S transaction for a previously verified AP2 authorization."""
    config = load_ap2_config()
    if os.getenv("NPG_ENABLE_PCI_TOOLS", "false").lower() != "true":
        raise AP2Error("NPG_ENABLE_PCI_TOOLS=true is required for the direct-card NPG adapter")
    if capture_type != "IMPLICIT":
        raise AP2Error("AP2 S2S currently supports IMPLICIT capture only")
    card = _card_payload(pan, expiry_date, cvv)
    now = int(time.time())
    with _database(config) as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM ap2_transactions WHERE challenge_id=?", (authorization_id,)
        ).fetchone()
        if row is None or row["status"] != "authorized":
            connection.rollback()
            raise AP2Error("authorization_id is unknown, not authorized, or already used")
        if row["expires_at"] <= now:
            connection.execute(
                "UPDATE ap2_transactions SET status='failed', updated_at=? WHERE challenge_id=?",
                (now, authorization_id),
            )
            connection.commit()
            raise AP2Error("AP2 authorization expired before payment initiation")
        connection.execute(
            "UPDATE ap2_transactions SET status='initiating', updated_at=? WHERE challenge_id=?",
            (now, authorization_id),
        )
        connection.commit()
    api_key = current_gateway_credentials().api_key
    if not api_key:
        _finish_failed_authorization(config, authorization_id, "missing_gateway_key")
        raise AP2Error("Nexi API key must be supplied by the trusted merchant client")
    payload: dict[str, Any] = {
        "card": card,
        "order": {
            "orderId": row["order_id"],
            "amount": str(row["amount"]),
            "currency": row["currency"],
        },
        "paymentSession": {
            "action": "PAY",
            "amount": str(row["amount"]),
            "capture": capture_type,
        },
    }
    try:
        environment = row["environment"]
        bases = {
            "test": "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v2/svs",
            "staging": "https://stg-ta.nexigroup.com/api/phoenix-0.0/psp/api/v2/svs",
            "production": "https://xpay.nexigroup.com/api/phoenix-0.0/psp/api/v2/svs",
        }
        if environment not in bases:
            raise AP2Error("NPG_AP2_ENVIRONMENT must be test, staging, or production")
        async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
            response = await client.post(
                f"{bases[environment]}/order/init",
                headers={"X-Api-Key": api_key, "Correlation-Id": str(uuid.uuid4())},
                json=payload,
            )
        try:
            result = response.json()
        except ValueError:
            result = {"responseText": response.text[:2000]}
        if response.status_code == 401:
            raise AP2Error(
                "NPG rejected S2S initialization (401 Unauthorized): verify that X-Api-Key "
                "is a Nexi test/staging API key for this merchant/terminal and is enabled for "
                "the selected test environment. This is separate from the MCP bearer token."
            )
        if response.status_code == 403:
            raise AP2Error(
                "NPG rejected S2S initialization (403 Forbidden): the test/staging key or "
                "merchant terminal may not be enabled for this S2S operation."
            )
        if response.status_code >= 400:
            error_details = _npg_error_details(result, api_key, pan, expiry_date, cvv)
            suffix = f": {error_details}" if error_details else ""
            raise AP2Error(f"NPG rejected S2S initialization ({response.status_code}){suffix}")
        operation = result.get("operation", result) if isinstance(result, dict) else {}
        operation_id = operation.get("operationId")
        three_ds_url = result.get("threeDSAuthUrl") or operation.get("threeDSAuthUrl")
        three_ds_request = result.get("threeDSAuthRequest") or operation.get("threeDSAuthRequest")
        operation_status = str(operation.get("operationResult") or operation.get("status") or "").upper()
        if operation_status in {"DECLINED", "DENIED_BY_RISK", "THREEDS_FAILED", "CANCELED", "FAILED"}:
            raise AP2Error(f"NPG declined S2S initialization ({operation_status})")
        if not isinstance(operation_id, str) or not operation_id:
            raise AP2Error("NPG S2S initialization response did not include an operationId")
        with _database(config) as connection:
            connection.execute(
                """UPDATE ap2_transactions SET status='initiated', operation_id=?, three_ds_url=?, updated_at=?
                    WHERE challenge_id=? AND status='initiating'""",
                (operation_id, three_ds_url, int(time.time()), authorization_id),
            )
    except Exception as exc:
        receipt = _finish_failed_authorization(config, authorization_id, str(exc))
        return {
            "authorization_id": authorization_id,
            "status": "Error",
            "error": str(exc)[:512],
            "payment_receipt_jwt": receipt,
        }
    return {
        "authorization_id": authorization_id,
        "operation_id": operation_id,
        "three_ds_required": bool(three_ds_url),
        "three_ds_auth_url": three_ds_url,
        "three_ds_auth_request": three_ds_request,
        "status": operation_status or "INITIATED",
    }


def _finish_failed_authorization(config: AP2Config, authorization_id: str, reason: str) -> str | None:
    now = int(time.time())
    with _database(config) as connection:
        row = connection.execute(
            "SELECT * FROM ap2_transactions WHERE challenge_id=?", (authorization_id,)
        ).fetchone()
        if row is None:
            return None
        reference = row["payment_reference"] or compute_sha256_b64url(authorization_id)
        receipt = _payment_receipt(
            config, reference, authorization_id, "Error", error=reason
        )
        connection.execute(
            """UPDATE ap2_transactions SET status='failed', payment_receipt_jwt=?, updated_at=?
                WHERE challenge_id=?""",
            (receipt, now, authorization_id),
        )
        connection.execute("DELETE FROM ap2_mandate_locks WHERE challenge_id=?", (authorization_id,))
        return receipt


async def complete_authorized_s2s(authorization_id: str) -> dict[str, Any]:
    """Complete NPG S2S after the cardholder's 3DS return and issue AP2 receipts."""
    config = load_ap2_config()
    api_key = current_gateway_credentials().api_key
    if not api_key:
        raise AP2Error("Nexi API key must be supplied by the trusted merchant client")
    now = int(time.time())
    with _database(config) as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM ap2_transactions WHERE challenge_id=?", (authorization_id,)
        ).fetchone()
        if row is None or row["status"] != "initiated" or not row["operation_id"]:
            connection.rollback()
            raise AP2Error("authorization_id has no pending S2S operation")
        connection.execute(
            "UPDATE ap2_transactions SET status='paying', updated_at=? WHERE challenge_id=?",
            (now, authorization_id),
        )
        connection.commit()
    try:
        environment = row["environment"]
        bases = {
            "test": "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v2/svs",
            "staging": "https://stg-ta.nexigroup.com/api/phoenix-0.0/psp/api/v2/svs",
            "production": "https://xpay.nexigroup.com/api/phoenix-0.0/psp/api/v2/svs",
        }
        if environment not in bases:
            raise AP2Error("NPG_AP2_ENVIRONMENT must be test, staging, or production")
        headers = {
            "X-Api-Key": api_key,
            "Correlation-Id": str(uuid.uuid4()),
            "Idempotency-Key": f"ap2-{authorization_id}",
            "Accept": "application/json",
        }
        async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
            response = await client.post(
                f"{bases[environment]}/operation/{row['operation_id']}/pay",
                headers=headers,
            )
        try:
            result = response.json()
        except ValueError:
            result = {"responseText": response.text[:2000]}
        if response.status_code >= 400:
            raise AP2Error(f"NPG rejected S2S completion ({response.status_code})")
        operation = result.get("operation", result) if isinstance(result, dict) else {}
        status = str(operation.get("operationResult") or operation.get("status") or "").upper()
        if not status or status in {"PENDING", "INITIATED", "IN_PROGRESS", "THREEDS_IN_PROGRESS"}:
            raise AP2Error("NPG has not returned a final payment result")
        success = status == "EXECUTED"
        receipt = _payment_receipt(
            config,
            row["payment_reference"],
            authorization_id,
            "Success" if success else "Error",
            psp_confirmation_id=row["operation_id"],
            error=None if success else status,
        )
        now = int(time.time())
        with _database(config) as connection:
            connection.execute("BEGIN IMMEDIATE")
            current = connection.execute(
                "SELECT open_payment_references, amount FROM ap2_transactions WHERE challenge_id=? AND status='paying'",
                (authorization_id,),
            ).fetchone()
            if current is None:
                connection.rollback()
                raise AP2Error("AP2 payment state changed before receipt persistence")
            if success:
                for reference in json.loads(current["open_payment_references"]):
                    connection.execute(
                        """INSERT INTO ap2_mandate_usage(mandate_reference, total_amount, total_uses, last_used_at)
                            VALUES (?, ?, 1, ?) ON CONFLICT(mandate_reference) DO UPDATE SET
                            total_amount=total_amount+excluded.total_amount,
                            total_uses=total_uses+1, last_used_at=excluded.last_used_at""",
                        (reference, current["amount"], now),
                    )
            connection.execute(
                "UPDATE ap2_transactions SET status=?, payment_receipt_jwt=?, updated_at=? WHERE challenge_id=?",
                ("completed" if success else "failed", receipt, now, authorization_id),
            )
            connection.execute("DELETE FROM ap2_mandate_locks WHERE challenge_id=?", (authorization_id,))
            connection.commit()
    except Exception as exc:
        receipt = _finish_failed_authorization(config, authorization_id, str(exc))
        return {
            "authorization_id": authorization_id,
            "status": "Error",
            "error": str(exc)[:512],
            "payment_receipt_jwt": receipt,
        }
    return {
        "authorization_id": authorization_id,
        "status": "Success" if success else "Error",
        "gateway_status": status,
        "payment_receipt_jwt": receipt,
    }


def register_ap2_tools(mcp: Any) -> None:
    """Expose deterministic AP2 tools only when explicitly enabled."""
    if not ap2_enabled():
        if ap2_required():
            raise RuntimeError("NPG_AP2_REQUIRED=true requires NPG_ENABLE_AP2_TOOLS=true")
        return
    # Fail at startup instead of serving an AP2 catalog that cannot verify.
    load_ap2_config()

    @mcp.tool()
    async def npg_ap2_create_challenge(
        checkout_jwt: str,
        order_id: str,
        payment_instrument_id: str,
        environment: str = "test",
    ) -> dict[str, Any]:
        """Verify merchant checkout and issue a single-use AP2 audience/nonce challenge."""
        return create_checkout_challenge(checkout_jwt, order_id, payment_instrument_id, environment)

    @mcp.tool()
    async def npg_ap2_authorize_payment(
        challenge_id: str,
        checkout_jwt: str,
        checkout_mandate: str,
        payment_mandate: str,
    ) -> dict[str, Any]:
        """Deterministically verify AP2 v0.2 Checkout/Payment Mandates and return signed receipts."""
        return authorize_checkout_and_payment(challenge_id, checkout_jwt, checkout_mandate, payment_mandate)

    if os.getenv("NPG_ENABLE_PCI_TOOLS", "false").lower() == "true":
        @mcp.tool()
        async def npg_ap2_s2s_init(
            authorization_id: str,
            pan: str,
            expiry_date: str,
            cvv: str = "",
            capture_type: str = "IMPLICIT",
        ) -> dict[str, Any]:
            """PCI-scoped S2S init for an AP2-authorized checkout; invoke only from trusted merchant backend code."""
            return await initiate_authorized_s2s(authorization_id, pan, expiry_date, cvv, capture_type)

        @mcp.tool()
        async def npg_ap2_s2s_pay(authorization_id: str) -> dict[str, Any]:
            """Complete AP2-authorized S2S after 3DS; returns an MPP-signed AP2 Payment Receipt."""
            return await complete_authorized_s2s(authorization_id)
