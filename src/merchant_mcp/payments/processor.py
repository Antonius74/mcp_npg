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

"""Entry point used by the agent layer to process payments."""

import logging
from typing import Any

from ucp_sdk.models.schemas.shopping.types.payment_instrument import (
    PaymentInstrument,
)

from .exceptions import (
    PaymentDeclinedError,
    PaymentValidationError,
    ThreeDSRedirectRequired,
)
from .models import PaymentContext, PaymentResult, PaymentStatus
from .registry import PaymentHandlerRegistry

logger = logging.getLogger(__name__)


# Summaries are only for logs; they never affect the payment flow itself.
def _root_model(value: Any) -> Any:
    return getattr(value, "root", value)


def _summarize_instrument(instrument: PaymentInstrument) -> dict[str, Any]:
    instrument_root = _root_model(instrument)
    credential = _root_model(getattr(instrument_root, "credential", None))
    return {
        "instrument_id": getattr(instrument_root, "id", None),
        "handler_id": getattr(instrument_root, "handler_id", None),
        "brand": getattr(instrument_root, "brand", None),
        "last_digits": getattr(instrument_root, "last_digits", None),
        "credential_type": getattr(credential, "type", None),
    }


def _summarize_context(context: PaymentContext) -> dict[str, Any]:
    return {
        "checkout_id": context.checkout_id,
        "amount": context.amount,
        "currency": context.currency,
        "buyer_email_present": bool(context.buyer_email),
        "has_risk_signals": context.risk_signals is not None,
        "instrument": _summarize_instrument(context.instrument),
    }


class PaymentProcessor:
    """Builds the payment context and dispatches to the right handler.

    Buyer-facing outcomes (decline, invalid instrument, 3DS redirect)
    are returned as PaymentResult values. Operational failures
    (misconfiguration, PSP outage) propagate to the caller.
    """

    def __init__(self, registry: PaymentHandlerRegistry) -> None:
        self._registry = registry

    async def process_payment(
        self,
        instrument: PaymentInstrument,
        risk_signals: Any | None = None,
        *,
        checkout_id: str | None = None,
        amount: int | None = None,
        currency: str | None = None,
        buyer_email: str | None = None,
        description: str | None = None,
    ) -> PaymentResult:
        """Process one payment attempt and return its outcome."""
        # The processor is the neutral hand-off point between the agent/tool
        # layer and individual payment handlers. By this stage the caller has
        # already chosen the checkout, amount, and instrument to charge.
        context = PaymentContext(
            instrument=instrument,
            risk_signals=risk_signals,
            checkout_id=checkout_id,
            amount=amount,
            currency=currency,
            buyer_email=buyer_email,
            description=description,
        )
        logger.info("Payment processor received attempt: %s", _summarize_context(context))
        handler = self._registry.resolve(context.handler_id)
        logger.info(
            "Resolved payment handler %s (instrument handler_id=%s)",
            handler.handler_id,
            context.handler_id,
        )
        try:
            # The resolved handler owns the PSP-specific logic (Google Pay/Nexi,
            # mock handler, future handlers, etc.).
            result = await handler.process(context)
            logger.info(
                "Payment handler %s completed with status=%s "
                "(checkout_id=%s, psp_operation_id=%s, redirect=%s)",
                handler.handler_id,
                result.status.value,
                context.checkout_id,
                result.psp_operation_id,
                bool(result.redirect_url),
            )
            return result
        except ThreeDSRedirectRequired as exc:
            # Redirect is a buyer-facing outcome, not an operational error, so
            # we normalize it into a PaymentResult for the caller.
            logger.info(
                "Payment handler %s requested 3DS redirect for checkout %s",
                handler.handler_id,
                context.checkout_id,
            )
            return PaymentResult(
                status=PaymentStatus.REQUIRES_REDIRECT,
                message=exc.message,
                redirect_url=exc.redirect_url,
            )
        except (PaymentDeclinedError, PaymentValidationError) as exc:
            # Declines and validation issues are also returned as business
            # outcomes. Misconfiguration or PSP outages are intentionally not
            # swallowed here and still propagate upward.
            logger.info(
                "Payment handler %s did not approve checkout %s [%s]: %s",
                handler.handler_id,
                context.checkout_id,
                exc.code,
                exc.message,
            )
            return PaymentResult(
                status=PaymentStatus.DECLINED,
                message=exc.message,
            )

    async def reconcile_payment(
        self,
        instrument: PaymentInstrument,
        *,
        checkout_id: str,
    ) -> PaymentResult:
        """Ask the PSP what happened to a payment started earlier.

        Same door as process_payment, same normalization: a refusal comes back
        as DECLINED rather than as an exception, while operational failures
        (PSP unreachable, unreadable body) propagate so the caller can decide
        to leave the checkout alone rather than resolve it wrongly.
        """
        context = PaymentContext(instrument=instrument, checkout_id=checkout_id)
        handler = self._registry.resolve(context.handler_id)
        try:
            result = await handler.reconcile(context)
            logger.info(
                "Payment handler %s reconciled checkout %s to status=%s",
                handler.handler_id,
                checkout_id,
                result.status.value,
            )
            return result
        except (PaymentDeclinedError, PaymentValidationError) as exc:
            logger.info(
                "Payment handler %s reconciled checkout %s to a refusal "
                "[%s]: %s",
                handler.handler_id,
                checkout_id,
                exc.code,
                exc.message,
            )
            return PaymentResult(
                status=PaymentStatus.DECLINED,
                message=exc.message,
            )
