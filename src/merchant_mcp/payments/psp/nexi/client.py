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

"""Thin async HTTP transport towards the Nexi XPay API.

Transport only: it never interprets business outcomes. Any HTTP status
is returned as-is in a NexiResponse, because the caller (gateway) needs
to inspect failures to drive the fallback logic. Only transport-level
failures (DNS, timeout, connection) raise PspUpstreamError.
"""

import logging
import uuid
from dataclasses import dataclass
from typing import Any

import httpx

from ...exceptions import PspUpstreamError
from .settings import NexiSettings

logger = logging.getLogger(__name__)


# This helper exists only for logs; the real payload still travels untouched.
def _summarize_payload(payload: dict[str, Any]) -> dict[str, Any]:
    order = payload.get("order")
    if not isinstance(order, dict):
        order = {}
    payment_data = payload.get("googlePayPaymentData")
    if not isinstance(payment_data, dict):
        payment_data = {}
    method_data = payment_data.get("paymentMethodData")
    if not isinstance(method_data, dict):
        method_data = {}
    info = method_data.get("info")
    if not isinstance(info, dict):
        info = {}
    tokenization = method_data.get("tokenizationData")
    if not isinstance(tokenization, dict):
        tokenization = {}
    card_details = info.get("cardDetails")
    return {
        "order_id": order.get("orderId"),
        "amount": order.get("amount"),
        "currency": order.get("currency"),
        "has_email": bool(str(payment_data.get("email") or "").strip()),
        "card_network": info.get("cardNetwork"),
        "last_digits": (
            str(card_details)[-4:] if isinstance(card_details, str) else None
        ),
        "tokenization_type": tokenization.get("type"),
    }


@dataclass(frozen=True)
class NexiResponse:
    """Normalized Nexi HTTP response."""

    status_code: int
    data: dict[str, Any]
    correlation_id: str | None = None

    @property
    def ok(self) -> bool:
        """True for 2xx responses."""
        return self.status_code < 400


def _build_headers(
    api_key: str, *, idempotency_key: str | None = None
) -> dict[str, str]:
    # correlation-id lets us correlate our request log with Nexi-side traces
    # and with the cid header returned by Nexi in the response.
    headers = {
        "x-api-key": api_key,
        "correlation-id": str(uuid.uuid4()),
        "content-type": "application/json",
        "accept": "*/*",
        "accept-language": "en,it;q=0.9",
        "cache-control": "no-cache",
    }
    # /orders/mit requires an Idempotency-Key; other endpoints omit it.
    if idempotency_key:
        headers["idempotency-key"] = idempotency_key
    logging.debug(headers)
    return headers


class NexiHttpClient:
    """Reusable async client for the Nexi XPay API.

    One instance per process: the underlying httpx.AsyncClient pools
    connections instead of opening a new one per payment, as the
    prototype did.
    """

    def __init__(
        self,
        settings: NexiSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    def _get_client(self) -> httpx.AsyncClient:
        """Create the AsyncClient lazily, on first use.

        Keeps registry/startup free of network objects: constructing
        the gateway must never fail because of proxy or socket setup.
        """
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self._settings.timeout_seconds,
                transport=self._transport,
            )
        return self._client

    async def post(
        self,
        url: str,
        payload: dict[str, Any],
        *,
        api_key: str | None = None,
        idempotency_key: str | None = None,
    ) -> NexiResponse:
        """POST a JSON payload to a Nexi endpoint.

        Args:
            url: Absolute endpoint URL.
            payload: JSON body.
            api_key: Override of the default API key (used by the
                gateway's fallback retry).

        Raises:
            PspUpstreamError: transport-level failure (connection,
                timeout, DNS). HTTP error statuses do NOT raise.
        """
        key = api_key or self._settings.googlepay_api_key
        headers = _build_headers(key, idempotency_key=idempotency_key)
        request_correlation_id = headers["correlation-id"]
        # The gateway already decided which endpoint/key to use. This transport
        # layer only sends the request and reports the raw HTTP result back.
        logger.info(
            "Calling Nexi endpoint %s: %s",
            url,
            {
                "request_correlation_id": request_correlation_id,
                "payload": _summarize_payload(payload),
            },
        )
        try:
            response = await self._get_client().post(
                url, headers=headers, json=payload
            )
        except httpx.HTTPError as exc:
            logger.warning(
                "Nexi transport error calling %s "
                "[request_correlation_id=%s]: %s",
                url,
                request_correlation_id,
                exc,
            )
            raise PspUpstreamError(
                f"Nexi connectivity error: {exc}", status_code=502
            ) from exc

        return self._normalize(response, url, request_correlation_id)

    async def get(
        self,
        url: str,
        *,
        api_key: str | None = None,
    ) -> NexiResponse:
        """GET a Nexi endpoint.

        Used to read an order back (GET /orders/{orderId}), which is the
        authoritative source for an authorization outcome. Same headers and
        same correlation-id handling as post(); no body, no idempotency key.

        Raises:
            PspUpstreamError: transport-level failure (connection, timeout,
                DNS). HTTP error statuses do NOT raise.
        """
        key = api_key or self._settings.googlepay_api_key
        headers = _build_headers(key)
        request_correlation_id = headers["correlation-id"]
        logger.info(
            "Reading Nexi endpoint %s: %s",
            url,
            {"request_correlation_id": request_correlation_id},
        )
        try:
            response = await self._get_client().get(url, headers=headers)
        except httpx.HTTPError as exc:
            logger.warning(
                "Nexi transport error reading %s "
                "[request_correlation_id=%s]: %s",
                url,
                request_correlation_id,
                exc,
            )
            raise PspUpstreamError(
                f"Nexi connectivity error: {exc}", status_code=502
            ) from exc

        return self._normalize(response, url, request_correlation_id)

    @staticmethod
    def _normalize(
        response: httpx.Response, url: str, request_correlation_id: str
    ) -> NexiResponse:
        """Turn an httpx response into a NexiResponse, whatever its body."""
        try:
            data = response.json()
        except ValueError:
            data = {"raw_response": response.text}
        if not isinstance(data, dict):
            data = {"raw_response": response.text}

        response_correlation_id = response.headers.get("cid")
        # cid is Nexi's response-side correlation id; logging both values makes
        # it easier to trace the same payment across our logs and Nexi support.
        logger.info(
            "Received Nexi response from %s "
            "(status=%s, request_correlation_id=%s, response_correlation_id=%s)",
            url,
            response.status_code,
            request_correlation_id,
            response_correlation_id,
        )

        return NexiResponse(
            status_code=response.status_code,
            data=data,
            correlation_id=response_correlation_id,
        )

    async def aclose(self) -> None:
        """Release the underlying connection pool, if created."""
        if self._client is not None:
            await self._client.aclose()
