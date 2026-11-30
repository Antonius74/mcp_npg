"""Nexi XPay/NPG gateway tools exposed by the merchant MCP service.

Credentials are supplied by the merchant client per MCP request. The generic REST tool deliberately
uses a fixed Nexi origin and rejects cardholder data fields in its JSON body.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP

from .auth import current_gateway_credentials
from .ap2_authorization import ap2_required, register_ap2_tools

REST_BASES = {
    "test": "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1",
    "staging": "https://stg-ta.nexigroup.com/api/phoenix-0.0/psp/api/v1",
    "production": "https://xpay.nexigroup.com/api/phoenix-0.0/psp/api/v1",
}
SVS_BASES = {
    "test": "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v2/svs",
    "staging": "https://stg-ta.nexigroup.com/api/phoenix-0.0/psp/api/v2/svs",
    "production": "https://xpay.nexigroup.com/api/phoenix-0.0/psp/api/v2/svs",
}
LEGACY_CHECKOUT = {
    "test": "https://coll-ecommerce.nexi.it/ecomm/ecomm/DispatcherServlet",
    "production": "https://ecommerce.nexi.it/ecomm/ecomm/DispatcherServlet",
}
LEGACY_BACKOFFICE = {
    "test": "https://coll-ecommerce.nexi.it/ecomm/api/bo",
    "production": "https://ecommerce.nexi.it/ecomm/api/bo",
}
LEGACY_RECURRING = {
    "test": "https://coll-ecommerce.nexi.it/ecomm/api/recurring/pagamentoRicorrente",
    "production": "https://ecommerce.nexi.it/ecomm/api/recurring/pagamentoRicorrente",
}


def _api_key(environment: str) -> str:
    if environment not in REST_BASES:
        raise ValueError("environment must be 'test', 'staging', or 'production'")
    key = current_gateway_credentials().api_key
    if not key:
        raise ValueError("enter the Nexi gateway API key in the MCP client or test UI")
    return key


def _safe_json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return {"responseText": response.text[:10000]}


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: "[REDACTED]"
            if re.sub(r"[^a-z]", "", str(key).lower())
            in {"pan", "cvv", "cvc", "cardnumber", "securitycode", "expirydate"}
            else _redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


def _contains_card_data(value: Any, in_card_object: bool = False) -> bool:
    if isinstance(value, dict):
        for key, item in value.items():
            normalized = re.sub(r"[^a-z]", "", str(key).lower())
            if normalized in {
                "pan", "cvv", "cvc", "cardnumber", "securitycode", "expirydate",
                "trackdata", "track1", "track2",
            }:
                return True
            if in_card_object and normalized in {"number", "expiry", "expiration"}:
                return True
            if _contains_card_data(item, in_card_object or normalized in {"card", "carddata"}):
                return True
    elif isinstance(value, list):
        return any(_contains_card_data(item, in_card_object) for item in value)
    return False


def _raise_gateway_error(response: httpx.Response, data: Any) -> None:
    if response.status_code >= 400:
        raise RuntimeError(
            json.dumps(
                {"status": response.status_code, "response": _redact(data)},
                ensure_ascii=False,
            )
        )


async def _rest(
    environment: str,
    method: str,
    path: str,
    body: dict | None = None,
    query: dict | None = None,
    idempotency_key: str | None = None,
) -> Any:
    if environment not in REST_BASES:
        raise ValueError("environment must be 'test', 'staging', or 'production'")
    if (
        not path.startswith("/")
        or path.startswith("//")
        or ".." in path
        or "?" in path
        or "#" in path
        or "\\" in path
    ):
        raise ValueError("path must be an absolute Nexi API path without traversal or query")
    method = method.upper()
    if method not in {"GET", "POST", "PATCH", "DELETE"}:
        raise ValueError("method must be GET, POST, PATCH or DELETE")
    if ap2_required() and method != "GET":
        raise ValueError("AP2 is required for gateway mutations; use the AP2 authorization flow")
    if body and _contains_card_data(body):
        raise ValueError("cardholder data is not accepted; use Nexi-hosted card collection")
    headers = {
        "X-Api-Key": _api_key(environment),
        "Correlation-Id": str(uuid.uuid4()),
        "Accept": "application/json",
    }
    if idempotency_key:
        if not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", idempotency_key):
            raise ValueError("idempotency_key must be at most 128 safe identifier characters")
        headers["Idempotency-Key"] = idempotency_key
    async with httpx.AsyncClient(timeout=httpx.Timeout(30), follow_redirects=False) as client:
        response = await client.request(
            method, REST_BASES[environment] + path, headers=headers, json=body, params=query
        )
    data = _safe_json(response)
    _raise_gateway_error(response, data)
    return _redact(data)


def _mac(raw: str, key: str) -> str:
    return hashlib.sha1((raw + key).encode("utf-8")).hexdigest()


def _minor_units(amount: str) -> str:
    raw = amount.strip().replace("€", "").replace(" ", "")
    try:
        value = Decimal(raw.replace(",", "."))
    except InvalidOperation as exc:
        raise ValueError("amount must be EUR cents or a decimal EUR amount") from exc
    if not value.is_finite() or value <= 0 or value.as_tuple().exponent < -2:
        raise ValueError("amount must be positive and have at most two decimal places")
    cents = int(value) if value == value.to_integral_value() and raw.isdigit() else int(value * 100)
    if not 1 <= cents <= 99_999_999:
        raise ValueError("amount must be from 1 cent to EUR 999,999.99")
    return str(cents)


def _legacy_credentials() -> tuple[str, str, str]:
    credentials = current_gateway_credentials()
    terminal = credentials.terminal
    alias = credentials.alias
    mac_key = credentials.legacy_mac_key
    if not terminal or not alias or not mac_key:
        raise ValueError("enter legacy gateway credentials in the MCP client or test UI")
    return terminal, alias, mac_key


def register_npg_gateway_tools(mcp: FastMCP) -> None:
    """Add the documented Nexi gateway surface to the existing merchant server."""

    @mcp.tool()
    async def npg_get_order(environment: str, order_id: str) -> Any:
        """Read an order by merchant order ID. This tool is read-only."""
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,27}", order_id):
            raise ValueError("order_id must be 1-27 safe identifier characters")
        return await _rest(environment, "GET", f"/orders/{order_id}")

    @mcp.tool()
    async def npg_get_operation(environment: str, operation_id: str) -> Any:
        """Read a payment operation by operation ID. This tool is read-only."""
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", operation_id):
            raise ValueError("operation_id must be 1-128 safe identifier characters")
        return await _rest(environment, "GET", f"/operations/{operation_id}")

    @mcp.tool()
    async def npg_list_payment_methods(environment: str, currency: str = "EUR") -> Any:
        """List payment methods available to this merchant. This tool is read-only."""
        if not re.fullmatch(r"[A-Z]{3}", currency):
            raise ValueError("currency must be an ISO 4217 alphabetic code")
        return await _rest(
            environment, "GET", "/payment_methods", query={"currency": currency}
        )

    @mcp.tool()
    async def npg_get_paybylink(environment: str, link_id: str) -> Any:
        """Read a Pay-by-Link request by link ID. This tool is read-only."""
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", link_id):
            raise ValueError("link_id must be 1-128 safe identifier characters")
        return await _rest(environment, "GET", f"/orders/paybylink/{link_id}")

    @mcp.tool()
    async def npg_rest_call(
        environment: str,
        method: str,
        path: str,
        body: dict | None = None,
        query: dict | None = None,
        idempotency_key: str | None = None,
    ) -> Any:
        """Call a documented Nexi XPay REST v1 endpoint using credentials supplied by the client.

        Supports orders, operations, captures/refunds/cancels, HPP, Pay-by-Link,
        Build, payment methods, contracts and merchant-enabled Disputeless APIs.
        For charge, capture, refund and cancellation operations, obtain explicit
        merchant approval before invoking this tool.
        """
        return await _rest(environment, method, path, body, query, idempotency_key)

    @mcp.tool()
    async def npg_create_hpp_order(
        environment: str,
        order_id: str,
        amount: str,
        currency: str,
        description: str,
        notification_url: str,
        return_url: str,
        cancel_url: str,
        customer_email: str | None = None,
        language: str = "ita",
        idempotency_key: str | None = None,
    ) -> Any:
        """Create a Nexi Hosted Payment Page order and return the hosted session."""
        payment_session = {
            "actionType": "PAY",
            "amount": amount,
            "language": language,
            "captureType": "IMPLICIT",
            "resultUrl": return_url,
            "cancelUrl": cancel_url,
            "notificationUrl": notification_url,
        }
        payload: dict[str, Any] = {
            "order": {
                "orderId": order_id,
                "amount": amount,
                "currency": currency,
                "description": description[:255],
            },
            "paymentSession": payment_session,
        }
        if customer_email:
            payload["customerInfo"] = {"cardHolderEmail": customer_email}
        return await _rest(
            environment,
            "POST",
            "/orders/hpp",
            payload,
            idempotency_key=idempotency_key or str(uuid.uuid4()),
        )

    @mcp.tool()
    async def npg_create_paybylink(
        environment: str,
        order_id: str,
        amount: str,
        currency: str,
        description: str,
        notification_url: str,
        expiration_date: str | None = None,
        idempotency_key: str | None = None,
    ) -> Any:
        """Create a Nexi Pay-by-Link payment request."""
        session: dict[str, Any] = {
            "actionType": "PAY",
            "amount": amount,
            "language": "ita",
            "notificationUrl": notification_url,
        }
        if expiration_date:
            session["expirationDate"] = expiration_date
        return await _rest(
            environment,
            "POST",
            "/orders/paybylink",
            {
                "order": {
                    "orderId": order_id,
                    "amount": amount,
                    "currency": currency,
                    "description": description[:255],
                },
                "paymentSession": session,
            },
            idempotency_key=idempotency_key or str(uuid.uuid4()),
        )

    @mcp.tool()
    async def npg_create_build_order(
        environment: str,
        order_id: str,
        amount: str,
        currency: str,
        description: str,
        merchant_url: str,
        notification_url: str,
        idempotency_key: str | None = None,
    ) -> Any:
        """Start Nexi Build; the cardholder enters card data in Nexi-hosted iframes."""
        return await _rest(
            environment,
            "POST",
            "/orders/build",
            {
                "order": {
                    "orderId": order_id,
                    "amount": amount,
                    "currency": currency,
                    "description": description[:255],
                },
                "paymentSession": {
                    "actionType": "PAY",
                    "amount": amount,
                    "language": "ita",
                    "notificationUrl": notification_url,
                },
                "merchantUrl": merchant_url,
            },
            idempotency_key=idempotency_key or str(uuid.uuid4()),
        )

    if os.getenv("NPG_ENABLE_PCI_TOOLS", "false").lower() == "true" and not ap2_required():
        @mcp.tool()
        async def npg_s2s_init(
            environment: str,
            order_id: str,
            amount: str,
            currency: str,
            pan: str,
            expiry_date: str,
            cvv: str = "",
            description: str = "",
            capture_type: str = "IMPLICIT",
        ) -> Any:
            """PCI-scoped direct card initiation. Disabled unless NPG_ENABLE_PCI_TOOLS=true.

            This tool must only be invoked directly by a PCI DSS SAQ D merchant
            backend, never through a conversational LLM. Complete any 3DS browser
            challenge before calling npg_s2s_pay.
            """
            if environment not in SVS_BASES or capture_type not in {"IMPLICIT", "EXPLICIT"}:
                raise ValueError("invalid environment or capture_type")
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,27}", order_id):
                raise ValueError("order_id must be 1-27 safe identifier characters")
            if not amount.isdigit() or int(amount) <= 0 or not re.fullmatch(r"[A-Z]{3}", currency):
                raise ValueError("amount must be positive minor units and currency ISO 4217")
            if not re.fullmatch(r"[0-9]{12,19}", pan) or not re.fullmatch(r"[0-9]{4,5}", expiry_date):
                raise ValueError("invalid card number or expiry format")
            if cvv and not re.fullmatch(r"[0-9]{3,4}", cvv):
                raise ValueError("cvv must contain 3 or 4 digits")
            key = _api_key(environment)
            payload: dict[str, Any] = {
                "card": {"pan": pan, "expiryDate": expiry_date},
                "order": {
                    "orderId": order_id,
                    "amount": amount,
                    "currency": currency,
                    **({"description": description[:255]} if description else {}),
                },
                "paymentSession": {"action": "PAY", "amount": amount, "capture": capture_type},
            }
            if cvv:
                payload["card"]["cvv"] = cvv
            async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
                response = await client.post(
                    f"{SVS_BASES[environment]}/order/init",
                    headers={"X-Api-Key": key, "Correlation-Id": str(uuid.uuid4())},
                    json=payload,
                )
            data = _safe_json(response)
            _raise_gateway_error(response, data)
            return _redact(data)

        @mcp.tool()
        async def npg_s2s_pay(environment: str, operation_id: str, idempotency_key: str = "") -> Any:
            """Complete a direct S2S operation after its 3DS/cardholder step has finished."""
            if environment not in SVS_BASES or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", operation_id):
                raise ValueError("invalid environment or operation_id")
            if idempotency_key and not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", idempotency_key):
                raise ValueError("idempotency_key must be at most 128 safe identifier characters")
            headers = {
                "X-Api-Key": _api_key(environment),
                "Correlation-Id": str(uuid.uuid4()),
                "Accept": "application/json",
            }
            if idempotency_key:
                headers["Idempotency-Key"] = idempotency_key
            async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
                response = await client.post(
                    f"{SVS_BASES[environment]}/operation/{operation_id}/pay", headers=headers
                )
            data = _safe_json(response)
            _raise_gateway_error(response, data)
            return _redact(data)

    @mcp.tool()
    async def npg_legacy_simple_payment(
        environment: str,
        transaction_code: str,
        amount: str,
        return_url: str,
        cancel_url: str,
        notification_url: str | None = None,
    ) -> Any:
        """Prepare a signed legacy Simple Payment browser form; does not charge by itself."""
        if ap2_required():
            raise ValueError("AP2 is required for gateway mutations; legacy checkout is disabled")
        if environment not in LEGACY_CHECKOUT:
            raise ValueError("environment must be 'test' or 'production'")
        if not re.fullmatch(r"[A-Za-z0-9]{2,30}", transaction_code):
            raise ValueError("transaction_code must be 2-30 alphanumeric characters")
        for name, url in (("return_url", return_url), ("cancel_url", cancel_url)):
            if not url.startswith("https://"):
                raise ValueError(f"{name} must use HTTPS")
        terminal, alias, mac_key = _legacy_credentials()
        amount_cents = _minor_units(amount)
        fields = {
            "alias": alias,
            "importo": amount_cents,
            "divisa": "EUR",
            "codTrans": transaction_code,
            "url": return_url,
            "url_back": cancel_url,
            "mac": _mac(
                f"codTrans={transaction_code}divisa=EURimporto={amount_cents}", mac_key
            ),
        }
        if notification_url:
            fields["urlpost"] = notification_url
        return {
            "action": LEGACY_CHECKOUT[environment],
            "method": "POST",
            "fields": fields,
            "terminal": terminal,
            "instructions": "Submit this form from the buyer browser; no payment starts before that POST.",
        }

    @mcp.tool()
    async def npg_legacy_backoffice(
        environment: str,
        operation: str,
        transaction_code: str = "",
        amount: str = "",
        period: str = "",
        channel: str = "All",
    ) -> Any:
        """Run legacy capture, void/refund, order lookup or order reporting."""
        if environment not in LEGACY_BACKOFFICE:
            raise ValueError("environment must be 'test' or 'production'")
        if operation not in {"capture", "void_or_refund", "order_details", "list_orders"}:
            raise ValueError("unsupported legacy backoffice operation")
        if ap2_required() and operation in {"capture", "void_or_refund"}:
            raise ValueError("AP2 is required for gateway mutations; use the AP2 authorization flow")
        terminal, alias, mac_key = _legacy_credentials()
        stamp = str(int(time.time() * 1000))
        if operation in {"capture", "void_or_refund"}:
            if not transaction_code or not amount.isdigit():
                raise ValueError("transaction_code and amount in cents are required")
            endpoint = "contabilizza" if operation == "capture" else "storna"
            fields = {
                "apikey": alias,
                "codiceTransazione": transaction_code,
                "importo": amount,
                "divisa": "978",
                "timeStamp": stamp,
            }
            raw_mac = (
                f"apiKey={alias}codiceTransazione={transaction_code}divisa=978"
                f"importo={amount}timeStamp={stamp}"
            )
        elif operation == "order_details":
            endpoint = "situazioneOrdine"
            fields = {"apikey": alias, "codiceTransazione": transaction_code, "timeStamp": stamp}
            raw_mac = f"apikey={alias}codiceTransazione={transaction_code}timeStamp={stamp}"
        else:
            endpoint = "reportOrdini"
            fields = {
                "apikey": alias,
                "codiceTransazione": transaction_code,
                "periodo": period,
                "canale": channel,
                "timeStamp": stamp,
            }
            raw_mac = (
                f"apiKey={alias}codiceTransazione={transaction_code}periodo={period}"
                f"canale={channel}timeStamp={stamp}"
            )
        fields["mac"] = _mac(raw_mac, mac_key)
        async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
            response = await client.post(
                f"{LEGACY_BACKOFFICE[environment]}/{endpoint}",
                json=fields,
                headers={"Accept": "application/json", "Content-Type": "application/json"},
            )
        data = _safe_json(response)
        _raise_gateway_error(response, data)
        return _redact(data)

    if os.getenv("NPG_ENABLE_LEGACY_CONTRACT_CHARGES", "false").lower() == "true":
        @mcp.tool()
        async def npg_legacy_contract_payment(
            environment: str,
            contract_id: str,
            transaction_code: str,
            amount: str,
            group_code: str,
        ) -> Any:
            """Charge a previously registered stored-card contract through the legacy recurring API."""
            if ap2_required():
                raise ValueError("AP2 is required for gateway mutations; legacy contract charges are disabled")
            if environment not in LEGACY_RECURRING:
                raise ValueError("environment must be 'test' or 'production'")
            terminal, alias, mac_key = _legacy_credentials()
            if not re.fullmatch(r"[A-Za-z0-9_-]{5,30}", contract_id):
                raise ValueError("contract_id must be a valid stored-card contract reference")
            if not re.fullmatch(r"[A-Za-z0-9]{2,30}", transaction_code):
                raise ValueError("transaction_code must be 2-30 alphanumeric characters")
            amount_cents = _minor_units(amount)
            if not re.fullmatch(r"[A-Za-z0-9_-]{4,10}", group_code):
                raise ValueError("group_code must be 4-10 safe identifier characters")
            stamp = str(int(time.time() * 1000))
            fields = {
                "apikey": alias,
                "numeroContratto": contract_id,
                "codiceTransazione": transaction_code,
                "importo": amount_cents,
                "divisa": "978",
                "codiceGruppo": group_code,
                "timeStamp": stamp,
            }
            fields["mac"] = _mac(
                f"apiKey={alias}numeroContratto={contract_id}codiceTransazione={transaction_code}"
                f"importo={amount_cents}divisa=978codiceGruppo={group_code}timeStamp={stamp}",
                mac_key,
            )
            async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
                response = await client.post(
                    LEGACY_RECURRING[environment],
                    json=fields,
                    headers={"Accept": "application/json", "Content-Type": "application/json"},
                )
            data = _safe_json(response)
            _raise_gateway_error(response, data)
            return _redact(data)

    @mcp.tool()
    async def npg_legacy_notification_mac(
        cod_trans: str,
        esito: str,
        importo: str,
        divisa: str,
        data: str,
        orario: str,
        cod_aut: str,
    ) -> dict[str, str]:
        """Calculate the expected legacy notification MAC for constant-time comparison."""
        _terminal, _alias, mac_key = _legacy_credentials()
        raw = (
            f"codTrans={cod_trans}esito={esito}importo={importo}divisa={divisa}"
            f"data={data}orario={orario}codAut={cod_aut}"
        )
        return {"mac": _mac(raw, mac_key)}

    register_ap2_tools(mcp)
