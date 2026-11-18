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

"""Google Pay payment handler (com.google.pay).

Implements the business-side obligations of the Google Pay UCP handler
spec: validate the instrument, extract the tokenized credential and
pass it through to the PSP gateway. The token is encrypted for the
gateway (PAYMENT_GATEWAY tokenization): this handler never decrypts it.
"""

import json
import logging
from typing import Any

from ..exceptions import PaymentValidationError
from ..models import PaymentContext, PaymentResult
from ..psp.base import PspGateway
from .base import PaymentHandler

logger = logging.getLogger(__name__)

_TOKENIZED_CREDENTIAL_TYPES = {"token", "payment_gateway"}


# Helpers below exist only to keep logs safe and compact.
def _root_model(value: Any) -> Any:
    return getattr(value, "root", value)


def _summarize_instrument(instrument: Any) -> dict[str, Any]:
    instrument_root = _root_model(instrument)
    credential = _root_model(getattr(instrument_root, "credential", None))
    return {
        "instrument_id": getattr(instrument_root, "id", None),
        "handler_id": getattr(instrument_root, "handler_id", None),
        "brand": getattr(instrument_root, "brand", None),
        "last_digits": getattr(instrument_root, "last_digits", None),
        "credential_type": getattr(credential, "type", None),
    }


def _summarize_payment_data(payment_data: dict[str, Any]) -> dict[str, Any]:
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
        "api_version": payment_data.get("apiVersion"),
        "api_version_minor": payment_data.get("apiVersionMinor"),
        "has_email": bool(str(payment_data.get("email") or "").strip()),
        "card_network": info.get("cardNetwork"),
        "last_digits": (
            str(card_details)[-4:] if isinstance(card_details, str) else None
        ),
        "tokenization_type": tokenization.get("type"),
    }


class GooglePayHandler(PaymentHandler):
    """Processes UCP card payment instruments produced by Google Pay."""

    handler_id = "google_pay"

    def __init__(
        self,
        gateway: PspGateway,
        *,
        handler_id: str | None = None,
    ) -> None:
        """Create the handler.

        Args:
            gateway: PSP gateway that will charge the token.
            handler_id: Override of the handler id, to match the id
                declared in the UCP profile if it differs.
        """
        if handler_id:
            self.handler_id = handler_id
        self._gateway = gateway

    async def process(self, context: PaymentContext) -> PaymentResult:
        """Validate the instrument and charge the token via the PSP."""
        logger.info(
            "Google Pay handler received instrument for checkout %s: %s",
            context.checkout_id,
            _summarize_instrument(context.instrument),
        )
        # Step 1: recover a Google Pay PaymentData object from the generic UCP
        # instrument sent by the client.
        payment_data = self._extract_googlepay_payment_data(context)
        logger.info(
            "Google Pay handler forwarding redacted PaymentData for checkout %s: %s",
            context.checkout_id,
            _summarize_payment_data(payment_data),
        )
        # Step 2: delegate the actual network call and Nexi-specific logic to
        # the PSP gateway. The handler itself stays focused on UCP validation.
        result = await self._gateway.pay_with_google_pay(context, payment_data)
        logger.info(
            "Google Pay handler completed checkout %s with status=%s "
            "(psp_operation_id=%s)",
            context.checkout_id,
            result.status.value,
            result.psp_operation_id,
        )
        return result

    def _extract_googlepay_payment_data(
        self, context: PaymentContext
    ) -> dict[str, Any]:
        """Map the UCP instrument to a Google Pay PaymentData object.

        Accepts both shapes seen in the wild:
            - credential.token contains the full Google Pay PaymentData
              JSON (apiVersion + paymentMethodData);
            - credential.token contains only the encrypted token string,
              in which case a minimal PaymentData wrapper is built.

        Raises:
            PaymentValidationError: missing or non-tokenized credential.
        """
        instrument = context.instrument.root

        credential = getattr(instrument, "credential", None)
        if credential is None:
            logger.warning(
                "Google Pay instrument is missing its credential for checkout %s.",
                context.checkout_id,
            )
            raise PaymentValidationError(
                "Google Pay instrument is missing the credential."
            )
        credential = getattr(credential, "root", credential)

        credential_type = str(getattr(credential, "type", "")).lower()
        if credential_type not in _TOKENIZED_CREDENTIAL_TYPES:
            logger.warning(
                "Google Pay credential has unsupported type for checkout %s: %s",
                context.checkout_id,
                credential_type or None,
            )
            raise PaymentValidationError(
                "Google Pay requires a tokenized credential, got "
                f"{credential_type!r}."
            )

        token = getattr(credential, "token", None)
        if not token or not str(token).strip():
            logger.warning(
                "Google Pay credential token is empty for checkout %s.",
                context.checkout_id,
            )
            raise PaymentValidationError(
                "Google Pay credential token is empty."
            )
        token = str(token)

        parsed = self._try_parse_json(token)
        if isinstance(parsed, dict) and "paymentMethodData" in parsed:
            logger.info(
                "Google Pay credential already contains full PaymentData "
                "for checkout %s.",
                context.checkout_id,
            )
            return parsed

        # Some credential providers send the full Google Pay PaymentData JSON,
        # while others only send the encrypted token. Wrap the raw token into
        # the minimal shape the Nexi endpoint expects without attempting to
        # decrypt or reinterpret it locally.
        logger.info(
            "Google Pay credential contains a raw token for checkout %s; "
            "wrapping it into minimal PaymentData.",
            context.checkout_id,
        )
        return self._wrap_raw_token(token, instrument)

    @staticmethod
    def _try_parse_json(token: str) -> Any:
        try:
            return json.loads(token)
        except (ValueError, TypeError):
            return None

    @staticmethod
    def _wrap_raw_token(token: str, instrument: Any) -> dict[str, Any]:
        # This wrapper recreates only the minimal Google Pay shape expected by
        # Nexi when the client/provider supplied just the encrypted token.
        payment_method_data: dict[str, Any] = {
            "type": "CARD",
            "tokenizationData": {
                "type": "PAYMENT_GATEWAY",
                "token": token,
            },
        }
        brand = getattr(instrument, "brand", None)
        if brand:
            payment_method_data["info"] = {
                "cardNetwork": str(brand).upper()
            }
        return {
            "apiVersion": 2,
            "apiVersionMinor": 0,
            "paymentMethodData": payment_method_data,
        }
