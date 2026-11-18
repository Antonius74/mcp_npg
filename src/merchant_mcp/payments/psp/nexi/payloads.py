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

"""Pure builders for Nexi XPay request bodies.

No I/O and no environment access: everything comes in via arguments,
so these functions are unit-testable against captured real payloads.

Reading tip for newcomers:
1. GooglePayHandler gives us a Google Pay PaymentData object.
2. NexiGateway calls build_googlepay_order_payload().
3. This module converts that generic data into the exact JSON body
   expected by Nexi's /orders/googlepay endpoint.
"""

import re
import uuid
from typing import Any

from ...exceptions import PaymentValidationError
from ...models import PaymentContext
from .settings import NexiSettings

_DEFAULT_BUYER_EMAIL = "buyer@example.com"
_DEFAULT_DESCRIPTION = "UCP purchase"
_ORDER_ID_MAX_LEN = 18


def sanitize_order_id(checkout_id: str) -> str:
    """Compact a checkout id into the alphanumeric Nexi orderId format."""
    compact = re.sub(r"[^A-Za-z0-9]", "", checkout_id)
    if not compact:
        compact = uuid.uuid4().hex
    return f"ucp{compact}"[:_ORDER_ID_MAX_LEN]


def derive_holder_name(email: str) -> str:
    """Derive a plausible card holder name from the buyer email."""
    local = (email.split("@")[0] if "@" in email else email).strip()
    local = re.sub(r"[^A-Za-z0-9._-]", " ", local)
    chunks = [chunk for chunk in re.split(r"[._\-\s]+", local) if chunk]
    if not chunks:
        return "UCP Buyer"
    if len(chunks) == 1:
        return chunks[0].capitalize()
    return f"{chunks[0].capitalize()} {chunks[1].capitalize()}"


def build_googlepay_order_payload(
    context: PaymentContext,
    settings: NexiSettings,
    googlepay_payment_data: dict[str, Any],
) -> dict[str, Any]:
    """Build the body for POST /orders/googlepay.

    Args:
        context: Payment context with checkout id, amount (minor units)
            and currency populated.
        settings: Validated Nexi settings.
        googlepay_payment_data: The Google Pay PaymentData object
            (apiVersion, paymentMethodData with tokenizationData).

    Raises:
        PaymentValidationError: required context fields are missing.
    """
    if not context.checkout_id:
        raise PaymentValidationError("checkout_id is required for Nexi orders.")
    if not context.amount or context.amount <= 0:
        raise PaymentValidationError(
            "A positive amount in minor units is required."
        )
    if not context.currency:
        raise PaymentValidationError("currency is required for Nexi orders.")
    if not googlepay_payment_data:
        raise PaymentValidationError("googlePayPaymentData is required.")

    # From this point on we enrich the Google payload with checkout metadata
    # that lives outside Google Pay itself (buyer email, order description,
    # amount, result URLs, terminal/customer identifiers, ...).
    email = (context.buyer_email or "").strip() or _DEFAULT_BUYER_EMAIL
    description = (context.description or "").strip() or _DEFAULT_DESCRIPTION

    # Nexi requires googlePayPaymentData.email. Google includes it in
    # the PaymentData only when emailRequired=true on the client, so
    # fall back to the checkout buyer email when it is missing.
    payment_data = {**googlepay_payment_data}
    if not str(payment_data.get("email") or "").strip():
        payment_data["email"] = email

    order_id = sanitize_order_id(context.checkout_id)
    result_url = settings.result_url.replace("{orderId}", order_id)

    payment_session: dict[str, Any] = {
        # paymentSession contains the PSP-side execution instructions, while
        # order contains buyer/order metadata and googlePayPaymentData carries
        # the tokenized payment credential.
        "actionType": "PAY",
        "amount": str(context.amount),
        "recurrence": {
            "action": "NO_RECURRING",
            "contractId": None,
            "contractType": None,
            "contractExpiryDate": None,
            "contractFrequency": None,
        },
        "captureType": settings.googlepay_capture_type,
        "exemptions": "NO_PREFERENCE",
        "language": settings.language,
        "resultUrl": result_url,
        "cancelUrl": settings.cancel_url,
    }
    if settings.notification_url:
        payment_session["notificationUrl"] = settings.notification_url

    return {
        "order": {
            # orderId must satisfy Nexi formatting rules; sanitize_order_id()
            # keeps it stable and reproducible from the checkout id.
            "orderId": sanitize_order_id(context.checkout_id),
            "amount": str(context.amount),
            "currency": context.currency.upper(),
            "customerId": settings.googlepay_terminal_id,
            "description": description,
            "customField": f"terminal:{settings.googlepay_terminal_id}",
            "customerInfo": {
                "cardHolderName": derive_holder_name(email),
                "cardHolderEmail": email,
            },
        },
        "paymentSession": payment_session,
        # The Google payload is forwarded almost as-is. We only ensure that
        # required fields like email are present before sending it to Nexi.
        "googlePayPaymentData": payment_data,
    }


_CONTRACT_ID_MAX_LEN = 18


def build_mit_order_payload(
    context: PaymentContext,
    settings: NexiSettings,
    contract_id: str,
) -> dict[str, Any]:
    """Build the body for POST /orders/mit.

    Charges a pre-existing MIT_UNSCHEDULED contract: the buyer is not
    present and no SCA/3DS step is involved, so the body only carries the
    order, the stored contractId and the capture type.

    Args:
        context: Payment context with checkout id, amount (minor units)
            and currency populated.
        settings: Validated Nexi settings (mit_capture_type is used).
        contract_id: Nexi contractId of the stored MIT_UNSCHEDULED contract
            to charge (max 18 chars).

    Raises:
        PaymentValidationError: required context fields are missing or the
            contractId is malformed.
    """
    if not context.checkout_id:
        raise PaymentValidationError("checkout_id is required for Nexi orders.")
    if not context.amount or context.amount <= 0:
        raise PaymentValidationError(
            "A positive amount in minor units is required."
        )
    if not context.currency:
        raise PaymentValidationError("currency is required for Nexi orders.")

    contract_id = (contract_id or "").strip()
    if not contract_id:
        raise PaymentValidationError("contractId is required for a MIT payment.")
    if len(contract_id) > _CONTRACT_ID_MAX_LEN:
        raise PaymentValidationError(
            f"contractId exceeds Nexi's {_CONTRACT_ID_MAX_LEN}-char limit."
        )

    email = (context.buyer_email or "").strip() or _DEFAULT_BUYER_EMAIL
    description = (context.description or "").strip() or _DEFAULT_DESCRIPTION

    return {
        "order": {
            "orderId": sanitize_order_id(context.checkout_id),
            "amount": str(context.amount),
            "currency": context.currency.upper(),
            "description": description,
            # customerInfo raises the transaction security level and the
            # chance of a frictionless authorization (Nexi recommendation).
            "customerInfo": {
                "cardHolderName": derive_holder_name(email),
                "cardHolderEmail": email,
            },
        },
        # contractId and captureType live at the top level of /orders/mit,
        # not inside paymentSession.recurrence (that is /orders/build only).
        "contractId": contract_id,
        "captureType": settings.mit_capture_type,
    }


def build_hpp_order_payload(
    context: PaymentContext,
    settings: NexiSettings,
    contract_id: str,
) -> dict[str, Any]:
    """Build the body for POST /orders/hpp.

    Charges an existing OneClick CIT contract with the cardholder present.
    Nexi answers with the URL of a hosted page where the buyer authenticates,
    so this flow never authorizes inline: per Nexi's OneClick documentation
    both the contract creation and every subsequent payment are subject to
    3D Secure. The buyer does not re-enter the card, which comes from the
    contract; the hosted page goes straight to the issuer challenge.

    The validation block mirrors build_mit_order_payload(). It is duplicated
    rather than extracted so the MIT path, which is in production use, is
    left untouched.

    Args:
        context: Payment context with checkout id, amount (minor units)
            and currency populated.
        settings: Validated Nexi settings (cit_* fields are used).
        contract_id: Nexi contractId of the stored CIT contract to charge
            (max 18 chars).

    Raises:
        PaymentValidationError: required context fields are missing or the
            contractId is malformed.
    """
    if not context.checkout_id:
        raise PaymentValidationError("checkout_id is required for Nexi orders.")
    if not context.amount or context.amount <= 0:
        raise PaymentValidationError(
            "A positive amount in minor units is required."
        )
    if not context.currency:
        raise PaymentValidationError("currency is required for Nexi orders.")

    contract_id = (contract_id or "").strip()
    if not contract_id:
        raise PaymentValidationError("contractId is required for a CIT payment.")
    if len(contract_id) > _CONTRACT_ID_MAX_LEN:
        raise PaymentValidationError(
            f"contractId exceeds Nexi's {_CONTRACT_ID_MAX_LEN}-char limit."
        )

    email = (context.buyer_email or "").strip() or _DEFAULT_BUYER_EMAIL
    description = (context.description or "").strip() or _DEFAULT_DESCRIPTION
    order_id = sanitize_order_id(context.checkout_id)

    order: dict[str, Any] = {
        "orderId": order_id,
        "amount": str(context.amount),
        "currency": context.currency.upper(),
        "description": description,
        "customerInfo": {
            "cardHolderName": derive_holder_name(email),
            "cardHolderEmail": email,
        },
    }
    # The contract is bound to the customerId it was created under. It is
    # optional for Nexi, but sending it reproduces the call verified against
    # the sandbox instead of assuming the contract resolves without it.
    if settings.cit_customer_id:
        order["customerId"] = settings.cit_customer_id

    return {
        "order": order,
        # Unlike /orders/mit, the CIT flow carries contractId inside
        # paymentSession.recurrence, together with the redirect URLs the
        # hosted page sends the buyer back to.
        "paymentSession": {
            "actionType": "PAY",
            "amount": str(context.amount),
            "recurrence": {
                "action": "SUBSEQUENT_PAYMENT",
                "contractId": contract_id,
                "contractType": "CIT",
            },
            "captureType": settings.cit_capture_type,
            "exemptions": settings.cit_exemptions,
            "language": settings.language,
            "resultUrl": settings.result_url.replace("{orderId}", order_id),
            "cancelUrl": settings.cancel_url,
        },
        # notificationUrl is deliberately omitted: nothing serves it today,
        # and the authorization outcome is read back with GET /orders/{orderId}.
    }
