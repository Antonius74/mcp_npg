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

"""Nexi XPay gateway: orchestration of payloads, client and responses.

The intelligence lives in the tested pure modules (payloads.py,
responses.py); this class only sequences the calls and implements the
fallback retry of the e2e prototype: when the dedicated Google Pay
endpoint/key is unauthorized, retry once against the XPay API base
endpoint with the base API key.
"""

import logging
import uuid
from typing import Any

from ...exceptions import (
    PaymentDeclinedError,
    PaymentValidationError,
    PspUpstreamError,
)
from ...models import PaymentContext, PaymentResult
from ..base import PspGateway
from .client import NexiHttpClient, NexiResponse
from .payloads import (
    build_googlepay_order_payload,
    build_hpp_order_payload,
    build_mit_order_payload,
    sanitize_order_id,
)
from .responses import (
    is_auth_error,
    nexi_error_code,
    parse_googlepay_response,
    parse_hpp_response,
    parse_mit_response,
    parse_order_status_response,
)
from .settings import NexiSettings

logger = logging.getLogger(__name__)

_FALLBACK_WARNING = {
    "code": "UCP_GOOGLEPAY_FALLBACK_ENDPOINT",
    "description": (
        "Primary Google Pay endpoint/key unauthorized. "
        "Processed using XPay API base fallback endpoint."
    ),
}


# Log summaries for the orchestration layer; the pure parser/builder modules
# remain unaware of logging and secret redaction.
def _summarize_context(context: PaymentContext) -> dict[str, Any]:
    return {
        "checkout_id": context.checkout_id,
        "amount": context.amount,
        "currency": context.currency,
        "buyer_email_present": bool(context.buyer_email),
    }


def _summarize_response(response: NexiResponse) -> dict[str, Any]:
    return {
        "status_code": response.status_code,
        "ok": response.ok,
        "correlation_id": response.correlation_id,
        "error_code": nexi_error_code(response.data),
    }


class NexiGateway(PspGateway):
    """PSP gateway for Nexi XPay (Build v3, /orders/googlepay)."""

    def __init__(
        self,
        settings: NexiSettings,
        client: NexiHttpClient | None = None,
    ) -> None:
        self._settings = settings
        self._client = client or NexiHttpClient(settings)

    async def pay_with_google_pay(
        self,
        context: PaymentContext,
        googlepay_payment_data: dict[str, Any],
    ) -> PaymentResult:
        """Charge a Google Pay token via POST /orders/googlepay."""
        # Step 1: build a Nexi-specific payload from the generic payment context
        # and the Google Pay PaymentData extracted by the handler.
        payload = build_googlepay_order_payload(
            context, self._settings, googlepay_payment_data
        )
        logger.info(
            "Calling Nexi Google Pay primary endpoint: %s",
            {
                **_summarize_context(context),
                "endpoint": self._settings.googlepay_endpoint,
                "fallback_enabled": self._settings.googlepay_enable_fallback,
            },
        )

        response = await self._client.post(
            self._settings.googlepay_endpoint,
            payload,
            api_key=self._settings.googlepay_api_key,
        )
        logger.info(
            "Nexi Google Pay primary response for checkout %s: %s",
            context.checkout_id,
            _summarize_response(response),
        )

        if not response.ok and self._should_retry_with_fallback(response):
            # Step 2: mirror the legacy prototype behavior. If the dedicated
            # Google Pay endpoint/key is unauthorized, retry once using the
            # base XPay endpoint and the base API key.
            response = await self._retry_with_fallback(
                payload,
                response,
                checkout_id=context.checkout_id,
            )

        try:
            # Step 3: interpret Nexi's raw HTTP payload into domain outcomes:
            # approved, declined, redirect required, or upstream error.
            result = parse_googlepay_response(response)
        except PaymentDeclinedError as exc:
            logger.info(
                "Nexi Google Pay declined checkout %s: %s | response=%s",
                context.checkout_id,
                exc.message,
                _summarize_response(response),
            )
            raise
        except PspUpstreamError as exc:
            logger.warning(
                "Nexi Google Pay upstream error for checkout %s "
                "(status=%s, correlation_id=%s): %s",
                context.checkout_id,
                exc.status_code,
                response.correlation_id,
                exc.message,
            )
            raise

        logger.info(
            "Nexi Google Pay approved checkout %s "
            "(psp_operation_id=%s, correlation_id=%s)",
            context.checkout_id,
            result.psp_operation_id,
            response.correlation_id,
        )
        return result

    async def pay_with_mit(
        self,
        context: PaymentContext,
        contract_id: str,
    ) -> PaymentResult:
        """Charge a stored MIT_UNSCHEDULED contract via POST /orders/mit.

        Merchant-initiated, frictionless flow: no 3DS redirect is expected.
        The base XPay api_key is used (not the Google Pay key), and a
        deterministic Idempotency-Key (derived from the orderId) protects
        against double-charging the contract on a retry.
        """
        payload = build_mit_order_payload(context, self._settings, contract_id)
        order_id = payload["order"]["orderId"]
        idempotency_key = str(uuid.uuid5(uuid.NAMESPACE_OID, order_id))
        logger.info(
            "Calling Nexi MIT endpoint: %s",
            {
                **_summarize_context(context),
                "endpoint": self._settings.mit_endpoint,
                "order_id": order_id,
            },
        )

        response = await self._client.post(
            self._settings.mit_endpoint,
            payload,
            api_key=self._settings.api_key,
            idempotency_key=idempotency_key,
        )
        logger.info(
            "Nexi MIT response for checkout %s: %s",
            context.checkout_id,
            _summarize_response(response),
        )

        try:
            result = parse_mit_response(response)
        except PaymentDeclinedError as exc:
            logger.info(
                "Nexi MIT declined checkout %s: %s | response=%s",
                context.checkout_id,
                exc.message,
                _summarize_response(response),
            )
            raise
        except PspUpstreamError as exc:
            logger.warning(
                "Nexi MIT upstream error for checkout %s "
                "(status=%s, correlation_id=%s): %s",
                context.checkout_id,
                exc.status_code,
                response.correlation_id,
                exc.message,
            )
            raise

        logger.info(
            "Nexi MIT approved checkout %s "
            "(psp_operation_id=%s, correlation_id=%s)",
            context.checkout_id,
            result.psp_operation_id,
            response.correlation_id,
        )
        return result

    async def pay_with_cit(
        self,
        context: PaymentContext,
        contract_id: str,
    ) -> PaymentResult:
        """Open a hosted payment page for a stored CIT contract.

        Customer-initiated: the cardholder is present and must clear a 3DS
        challenge, so this never returns an approval. On success the result
        carries the hostedPage URL to hand to the buyer; the authorization
        outcome is read back later with GET /orders/{orderId}.

        No endpoint fallback (that exists for Google Pay only) and no
        Idempotency-Key (only /orders/mit requires one): this call creates a
        payment session, it does not charge the card.
        """
        payload = build_hpp_order_payload(context, self._settings, contract_id)
        order_id = payload["order"]["orderId"]
        logger.info(
            "Calling Nexi HPP endpoint: %s",
            {
                **_summarize_context(context),
                "endpoint": self._settings.hpp_endpoint,
                "order_id": order_id,
            },
        )

        response = await self._client.post(
            self._settings.hpp_endpoint,
            payload,
            api_key=self._settings.api_key,
        )
        logger.info(
            "Nexi HPP response for checkout %s: %s",
            context.checkout_id,
            _summarize_response(response),
        )

        try:
            result = parse_hpp_response(response)
        except PspUpstreamError as exc:
            logger.warning(
                "Nexi HPP upstream error for checkout %s "
                "(status=%s, correlation_id=%s): %s",
                context.checkout_id,
                exc.status_code,
                response.correlation_id,
                exc.message,
            )
            raise

        # The URL is not logged: it is a one-shot handoff for this buyer.
        logger.info(
            "Nexi hosted page created for checkout %s "
            "(order_id=%s, correlation_id=%s)",
            context.checkout_id,
            order_id,
            response.correlation_id,
        )
        return result

    async def get_order_status(self, context: PaymentContext) -> PaymentResult:
        """Read the authoritative outcome via GET /orders/{orderId}.

        The orderId is not stored anywhere: sanitize_order_id is deterministic,
        so it is recomputed from the checkout id. Nexi does not echo the
        contractId on subsequent payments, so the orderId is the only usable
        correlation key.
        """
        if not context.checkout_id:
            raise PaymentValidationError(
                "checkout_id is required to read a Nexi order status."
            )
        order_id = sanitize_order_id(context.checkout_id)
        url = f"{self._settings.api_base}/orders/{order_id}"
        logger.info(
            "Reading Nexi order status: %s",
            {"checkout_id": context.checkout_id, "order_id": order_id},
        )

        response = await self._client.get(url, api_key=self._settings.api_key)
        logger.info(
            "Nexi order status for checkout %s: %s",
            context.checkout_id,
            _summarize_response(response),
        )

        try:
            result = parse_order_status_response(response)
        except PaymentDeclinedError as exc:
            logger.info(
                "Nexi refused checkout %s: %s | response=%s",
                context.checkout_id,
                exc.message,
                _summarize_response(response),
            )
            raise
        except PspUpstreamError as exc:
            logger.warning(
                "Nexi order status unreadable for checkout %s "
                "(status=%s, correlation_id=%s): %s",
                context.checkout_id,
                exc.status_code,
                response.correlation_id,
                exc.message,
            )
            raise

        logger.info(
            "Nexi order status for checkout %s resolved to %s "
            "(psp_operation_id=%s)",
            context.checkout_id,
            result.status.value,
            result.psp_operation_id,
        )
        return result

    async def aclose(self) -> None:
        """Release the underlying HTTP client."""
        await self._client.aclose()

    def _fallback_target(self) -> tuple[str, str]:
        return (
            f"{self._settings.api_base}/orders/googlepay",
            self._settings.api_key,
        )

    def _should_retry_with_fallback(self, response: NexiResponse) -> bool:
        # Retry only on auth-style failures and only if the fallback target is
        # genuinely different from the primary target.
        if not self._settings.googlepay_enable_fallback:
            return False
        if not is_auth_error(response):
            return False
        endpoint, api_key = self._fallback_target()
        is_same_target = (
            endpoint == self._settings.googlepay_endpoint
            and api_key == self._settings.googlepay_api_key
        )
        return not is_same_target

    async def _retry_with_fallback(
        self,
        payload: dict[str, Any],
        primary: NexiResponse,
        *,
        checkout_id: str | None = None,
    ) -> NexiResponse:
        endpoint, api_key = self._fallback_target()
        logger.warning(
            "Nexi Google Pay primary endpoint unauthorized for checkout %s: %s; "
            "retrying on %s",
            checkout_id,
            _summarize_response(primary),
            endpoint,
        )
        fallback = await self._client.post(endpoint, payload, api_key=api_key)
        logger.info(
            "Nexi Google Pay fallback response for checkout %s: %s",
            checkout_id,
            _summarize_response(fallback),
        )

        if not fallback.ok:
            logger.warning(
                "Nexi Google Pay fallback failed for checkout %s: %s",
                checkout_id,
                _summarize_response(fallback),
            )
            raise PspUpstreamError(
                "Nexi /orders/googlepay failed on primary and fallback.",
                status_code=fallback.status_code,
                payload={
                    "primaryAttempt": primary.data,
                    "fallbackAttempt": fallback.data,
                },
            )

        data = dict(fallback.data)
        warnings = data.get("warnings")
        warning_list = list(warnings) if isinstance(warnings, list) else []
        # Preserve the successful Nexi payload but annotate it so callers know
        # the payment went through the fallback path.
        warning_list.append(dict(_FALLBACK_WARNING))
        data["warnings"] = warning_list
        logger.info(
            "Nexi Google Pay fallback succeeded for checkout %s "
            "(correlation_id=%s)",
            checkout_id,
            fallback.correlation_id,
        )
        return NexiResponse(
            status_code=fallback.status_code,
            data=data,
            correlation_id=fallback.correlation_id,
        )
