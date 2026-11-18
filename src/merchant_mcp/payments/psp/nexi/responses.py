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

"""Pure parsers for Nexi XPay responses.

Translates raw Nexi payloads into the package's domain language:
PaymentResult on success, typed exceptions otherwise. No I/O.

This is the final translation step of the Google Pay and MIT flows:
raw HTTP status/body from Nexi in, domain-level outcome out.
"""

from typing import Any

from ...exceptions import (
    PaymentDeclinedError,
    PspUpstreamError,
)
from ...models import PaymentResult, PaymentStatus
from .client import NexiResponse

_AUTH_ERROR_CODES = {"401 UNAUTHORIZED", "PS0057"}

# operation.operationResult is the business outcome both /orders/googlepay and
# /orders/mit return on HTTP 200. We classify it with an allowlist, not a
# denylist: only explicitly-approved results approve the payment, everything
# unmapped fails closed. This prevents a non-terminal result (e.g. PENDING or
# THREEDS_VALIDATED) or a future Nexi value from being silently approved.
_APPROVED_RESULTS = {
    "AUTHORIZED",  # authorised (capture may still be pending if EXPLICIT)
    "EXECUTED",    # payment confirmed / verification successful
}
_PENDING_RESULTS = {
    "PENDING",  # in progress; final outcome arrives via notificationUrl
}
_DECLINED_RESULTS = {
    "DECLINED",
    "DENIED_BY_RISK",
    "THREEDS_FAILED",
    "FAILED",
    "CANCELED",
    "VOIDED",
    "REFUNDED",
}


def _response_payload(data: Any) -> dict[str, Any] | None:
    if not isinstance(data, dict):
        return None
    operation = data.get("operation")
    if isinstance(operation, dict):
        return operation
    return data


def nexi_error_code(data: Any) -> str | None:
    """Extract the first error code from a Nexi error payload."""
    if not isinstance(data, dict):
        return None
    errors = data.get("errors")
    if not isinstance(errors, list) or not errors:
        return None
    first = errors[0]
    if not isinstance(first, dict):
        return None
    code = first.get("code")
    return str(code).strip() if code is not None else None


def nexi_error_summary(data: Any) -> str:
    """Build a short human-readable summary of a Nexi error payload."""
    if not isinstance(data, dict):
        return "Unexpected Nexi response."
    errors = data.get("errors")
    if isinstance(errors, list) and errors:
        parts = []
        for item in errors:
            if isinstance(item, dict):
                code = item.get("code")
                description = item.get("description")
                parts.append(
                    " ".join(str(p) for p in (code, description) if p)
                )
        if parts:
            return "; ".join(parts)
    return str(data.get("error") or data.get("raw_response") or "Nexi error.")


def is_auth_error(response: NexiResponse) -> bool:
    """Whether the response is an authentication/authorization failure.

    Drives the gateway's fallback retry with the base endpoint and key,
    mirroring the prototype's _is_googlepay_auth_error. Keyed off the HTTP
    status code so it also catches Nexi's empty-body 401/403.
    """
    if response.status_code in {401, 403}:
        return True
    return nexi_error_code(response.data) in _AUTH_ERROR_CODES


def _interpret_operation(data: dict[str, Any], *, flow: str) -> PaymentResult:
    """Map a Nexi 200 body (operation envelope) to a PaymentResult.

    Shared by the Google Pay and MIT flows: both return the same
    operation/operationResult envelope on HTTP 200.

    Classification is allowlist-based and fails closed:
        - declined results               -> PaymentDeclinedError
        - PENDING                        -> PaymentResult(status=PENDING)
        - AUTHORIZED / EXECUTED          -> PaymentResult(status=APPROVED)
        - empty / unknown / non-terminal -> PspUpstreamError (never approved)

    Raises:
        PaymentDeclinedError: the operation result is a decline.
        PspUpstreamError: missing operation, or an operationResult that is
            not a recognised terminal outcome (so it is never approved by
            default).
    """
    operation = data.get("operation")
    if not isinstance(operation, dict):
        raise PspUpstreamError(
            "Unexpected Nexi response shape: missing operation.",
            status_code=502,
            payload=data,
        )

    # Nexi conveys business outcomes via operationResult even on HTTP 200,
    # so the outcome must be read here, not from the status code alone.
    operation_result = str(operation.get("operationResult") or "").upper()
    operation_id = operation.get("operationId")

    if operation_result in _DECLINED_RESULTS:
        raise PaymentDeclinedError(
            f"Nexi declined the {flow} payment ({operation_result})."
        )

    if operation_result in _PENDING_RESULTS:
        return PaymentResult(
            status=PaymentStatus.PENDING,
            message=(
                f"Nexi {flow} payment pending; the final outcome will arrive "
                "via notification."
            ),
            psp_operation_id=str(operation_id) if operation_id else None,
            raw_response=data,
        )

    if operation_result in _APPROVED_RESULTS:
        return PaymentResult(
            status=PaymentStatus.APPROVED,
            message=f"Nexi {flow} payment approved.",
            psp_operation_id=str(operation_id) if operation_id else None,
            raw_response=data,
        )

    # Fail closed. An empty operationResult, an unknown/future value, or a
    # non-terminal authentication outcome such as THREEDS_VALIDATED ("3DS OK
    # or skipped") must never be treated as an approval. If a real successful
    # response is observed carrying one of these, add it to _APPROVED_RESULTS.
    raise PspUpstreamError(
        f"Unhandled Nexi operationResult for {flow}: {operation_result!r}.",
        status_code=502,
        payload=data,
    )


def parse_googlepay_response(response: NexiResponse) -> PaymentResult:
    """Interpret the /orders/googlepay response.

    Per the official API, /orders/googlepay returns the operation envelope on
    HTTP 200 and an empty body on 401/403/404; it does not return the XPay
    Build redirect state (REDIRECTED_TO_EXTERNAL_DOMAIN / url), so no 3DS
    redirect is decoded here.

    Raises:
        PaymentDeclinedError: the operation result is a decline.
        PspUpstreamError: HTTP error or unexpected/unhandled response.

    Returns:
        PaymentResult: approved or pending outcome with the Nexi operationId.
    """
    data = response.data

    if not response.ok:
        # HTTP-level failures are operational/upstream problems, not buyer
        # declines, so they propagate as PspUpstreamError.
        raise PspUpstreamError(
            f"Nexi /orders/googlepay failed: {nexi_error_summary(data)}",
            status_code=response.status_code,
            payload=data,
        )

    payload = _response_payload(data)
    if payload is None:
        raise PspUpstreamError(
            "Unexpected Nexi response shape.",
            status_code=502,
            payload=data,
        )

    if nexi_error_code(data) is not None:
        raise PspUpstreamError(
            f"Nexi /orders/googlepay failed: {nexi_error_summary(data)}",
            status_code=502,
            payload=data,
        )

    operation_result = str(
        payload.get("operationResult") or data.get("operationResult") or ""
    ).upper()
    operation_id = (
        payload.get("operationId")
        or data.get("operationId")
        or data.get("transactionId")
    )

    if operation_result in _DECLINED_RESULTS:
        raise PaymentDeclinedError(
            f"Nexi declined the Google Pay payment ({operation_result})."
        )

    if operation_result in _PENDING_RESULTS:
        return PaymentResult(
            status=PaymentStatus.PENDING,
            message=(
                "Nexi Google Pay payment pending; the final outcome will "
                "arrive via notification."
            ),
            psp_operation_id=str(operation_id) if operation_id else None,
            raw_response=data,
        )

    if operation_result in _APPROVED_RESULTS or (
        not operation_result and isinstance(data, dict) and "operation" not in data
    ):
        return PaymentResult(
            status=PaymentStatus.APPROVED,
            message="Nexi Google Pay payment approved.",
            psp_operation_id=str(operation_id) if operation_id else None,
            raw_response=data,
        )

    raise PspUpstreamError(
        f"Unhandled Nexi operationResult for Google Pay: {operation_result!r}.",
        status_code=502,
        payload=data,
    )


def parse_mit_response(response: NexiResponse) -> PaymentResult:
    """Interpret the /orders/mit response (frictionless MIT, no 3DS).

    A MIT_UNSCHEDULED charge is merchant-initiated: the buyer is not
    present, so no 3DS redirect is expected. The business outcome is read
    from operation.operationResult, as for the Google Pay flow.

    Raises:
        PaymentDeclinedError: the operation result is a decline.
        PspUpstreamError: HTTP error or unexpected/unhandled response.

    Returns:
        PaymentResult: approved or pending outcome with the Nexi operationId.
    """
    data = response.data

    if not response.ok:
        raise PspUpstreamError(
            f"Nexi /orders/mit failed: {nexi_error_summary(data)}",
            status_code=response.status_code,
            payload=data,
        )

    return _interpret_operation(data, flow="MIT")


def parse_hpp_response(response: NexiResponse) -> PaymentResult:
    """Interpret the /orders/hpp response (customer-initiated, 3DS).

    The Hosted Payment Page never authorizes inline: on success Nexi returns
    'hostedPage', the URL the buyer must visit to authenticate, plus a
    'securityToken' scoped to that order. The whole body is kept in
    raw_response, so the token stays available to the caller without this
    parser having to know what it is for.

    Fails closed like the rest of this module: a body without a usable
    hostedPage is an upstream error, never an approval.

    Raises:
        PspUpstreamError: HTTP error, Nexi error payload, or a 200 with no
            hostedPage.

    Returns:
        PaymentResult: REQUIRES_REDIRECT, carrying the hosted page URL.
    """
    data = response.data

    if not response.ok:
        raise PspUpstreamError(
            f"Nexi /orders/hpp failed: {nexi_error_summary(data)}",
            status_code=response.status_code,
            payload=data,
        )

    if nexi_error_code(data) is not None:
        raise PspUpstreamError(
            f"Nexi /orders/hpp failed: {nexi_error_summary(data)}",
            status_code=502,
            payload=data,
        )

    hosted_page = str(data.get("hostedPage") or "").strip()
    if not hosted_page:
        raise PspUpstreamError(
            "Nexi /orders/hpp returned no hostedPage.",
            status_code=502,
            payload=data,
        )

    return PaymentResult(
        status=PaymentStatus.REQUIRES_REDIRECT,
        message=(
            "Nexi requires the buyer to authenticate on the hosted payment "
            "page before the payment can be authorized."
        ),
        redirect_url=hosted_page,
        raw_response=data,
    )


def parse_order_status_response(response: NexiResponse) -> PaymentResult:
    """Interpret GET /orders/{orderId}, the authoritative payment outcome.

    This body has a DIFFERENT shape from every POST response in this module:
    it carries 'operations' (a list) plus 'orderStatus', not a single
    'operation' envelope, so _interpret_operation cannot be reused. Shape
    verified against the Nexi staging environment.

    Two facts about that body drive the code below:
      - the AUTHORIZATION operation exists from the moment the order is
        created, with operationResult PENDING and an EMPTY additionalData, and
        it then mutates in place. So additionalData is never read here, and
        PENDING is a normal, expected state.
      - with captureType EXPLICIT a capture operation appears alongside the
        authorization, which is why the authorization is selected explicitly
        instead of taking operations[0].

    Raises:
        PaymentDeclinedError: the authorization was refused or the 3DS
            authentication failed.
        PspUpstreamError: HTTP error, no usable authorization operation, or an
            operationResult that is not a recognised outcome (fails closed).

    Returns:
        PaymentResult: APPROVED once authorized, PENDING while the buyer is
            still authenticating.
    """
    data = response.data

    if not response.ok:
        raise PspUpstreamError(
            f"Nexi GET /orders failed: {nexi_error_summary(data)}",
            status_code=response.status_code,
            payload=data,
        )

    operations = data.get("operations")
    if not isinstance(operations, list):
        raise PspUpstreamError(
            "Unexpected Nexi order status shape: missing operations.",
            status_code=502,
            payload=data,
        )

    operation = _latest_authorization(operations)
    if operation is None:
        raise PspUpstreamError(
            "No authorization operation on the Nexi order.",
            status_code=502,
            payload=data,
        )

    operation_result = str(operation.get("operationResult") or "").upper()
    operation_id = operation.get("operationId")

    if operation_result in _DECLINED_RESULTS:
        raise PaymentDeclinedError(
            f"Nexi refused the payment ({operation_result})."
        )

    if operation_result in _PENDING_RESULTS:
        return PaymentResult(
            status=PaymentStatus.PENDING,
            # Not "awaiting a notification": nothing serves notificationUrl.
            # PENDING here means the buyer has not finished authenticating, so
            # the checkout stays escalated and is read again later.
            message="Nexi payment still pending buyer authentication.",
            psp_operation_id=str(operation_id) if operation_id else None,
            raw_response=data,
        )

    if operation_result in _APPROVED_RESULTS:
        return PaymentResult(
            status=PaymentStatus.APPROVED,
            message="Nexi payment authorized.",
            psp_operation_id=str(operation_id) if operation_id else None,
            raw_response=data,
        )

    raise PspUpstreamError(
        f"Unhandled Nexi operationResult on order status: {operation_result!r}.",
        status_code=502,
        payload=data,
    )


def _latest_authorization(operations: list[Any]) -> dict[str, Any] | None:
    """The most recent non-cancelled AUTHORIZATION among the operations."""
    candidates = [
        item
        for item in operations
        if isinstance(item, dict)
        and str(item.get("operationType") or "").upper() == "AUTHORIZATION"
        and not str(item.get("cancelledOperationId") or "").strip()
    ]
    if not candidates:
        return None
    # operationTime is an ISO-like "YYYY-MM-DD HH:MM:SS.mmm" string, so a
    # lexicographic max is chronological.
    return max(candidates, key=lambda item: str(item.get("operationTime") or ""))
