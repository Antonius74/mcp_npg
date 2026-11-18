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

"""Nexi payment handler (nexi).

Charges a pre-existing Nexi contract whose contractId travels as the UCP
instrument credential token. The credential TYPE decides the nature of the
transaction, and therefore the endpoint:

    nexi_contract      MIT_UNSCHEDULED. The buyer is not present, the
                       mandate was collected earlier, no SCA. -> /orders/mit
    nexi_contract_cit  CIT. The buyer is present and must authenticate,
                       so the result is a redirect, not an approval.
                       -> /orders/hpp

The discriminator is the credential type rather than a setting, so the two
kinds of card can coexist in the same wallet and the MIT path is untouched.
"""

import logging

from ..exceptions import PaymentValidationError
from ..models import PaymentContext, PaymentResult
from ..psp.base import PspGateway
from .base import PaymentHandler

logger = logging.getLogger(__name__)

# Exact matches, never prefixes: "nexi_contract_cit" starts with
# "nexi_contract", so a startswith() check here would route every CIT card
# to the merchant-initiated endpoint.
_MIT_CREDENTIAL_TYPE = "nexi_contract"
_CIT_CREDENTIAL_TYPE = "nexi_contract_cit"
_CONTRACT_CREDENTIAL_TYPES = {_MIT_CREDENTIAL_TYPE, _CIT_CREDENTIAL_TYPE}


class NexiHandler(PaymentHandler):
    """Processes UCP card instruments backed by a stored Nexi contract."""

    handler_id = "nexi"

    def __init__(
        self,
        gateway: PspGateway,
        *,
        handler_id: str | None = None,
    ) -> None:
        """Create the handler.

        Args:
            gateway: PSP gateway that will charge the stored contract.
            handler_id: Override of the handler id, to match the id
                declared in the UCP profile if it differs.
        """
        if handler_id:
            self.handler_id = handler_id
        self._gateway = gateway

    async def process(self, context: PaymentContext) -> PaymentResult:
        """Validate the instrument and charge the stored contract.

        A CIT credential is customer-initiated: the gateway answers with a
        redirect to the hosted page where the buyer authenticates, never with
        an approval. A MIT credential keeps the existing frictionless path.
        """
        credential_type, contract_id = self._extract_credential(context)

        if credential_type == _CIT_CREDENTIAL_TYPE:
            logger.info(
                "Nexi CIT handler opening hosted page for checkout %s",
                context.checkout_id,
            )
            return await self._gateway.pay_with_cit(context, contract_id)

        logger.info(
            "Nexi MIT handler charging stored contract for checkout %s",
            context.checkout_id,
        )
        return await self._gateway.pay_with_mit(context, contract_id)

    async def reconcile(self, context: PaymentContext) -> PaymentResult:
        """Ask Nexi what actually happened to this checkout's payment.

        Only the CIT path leaves anything to reconcile: a MIT charge is
        resolved inline by /orders/mit, so asking for it here would mean the
        caller is confused about which flow it is in.
        """
        credential_type, _contract_id = self._extract_credential(context)
        if credential_type != _CIT_CREDENTIAL_TYPE:
            raise PaymentValidationError(
                f"Only {_CIT_CREDENTIAL_TYPE!r} payments can be reconciled, "
                f"got {credential_type!r}."
            )

        logger.info(
            "Nexi CIT handler reading order status for checkout %s",
            context.checkout_id,
        )
        return await self._gateway.get_order_status(context)

    def _extract_credential(self, context: PaymentContext) -> tuple[str, str]:
        """Pull the credential type and the Nexi contractId from the token.

        Returns:
            tuple[str, str]: the normalized credential type and contractId.

        Raises:
            PaymentValidationError: the credential is missing, of the wrong
                type, or carries no contractId.
        """
        instrument = context.instrument.root
        credential = getattr(instrument, "credential", None)
        credential = getattr(credential, "root", credential)

        token = getattr(credential, "token", None) if credential is not None else None
        token = str(token).strip() if token else ""

        if credential is None:
            logger.warning(
                "Nexi instrument is missing its credential for checkout %s.",
                context.checkout_id,
            )
            raise PaymentValidationError(
                "Nexi instrument is missing the credential."
            )

        credential_type = str(getattr(credential, "type", "")).lower()
        if credential_type not in _CONTRACT_CREDENTIAL_TYPES:
            logger.warning(
                "Nexi credential has unsupported type for checkout %s: %s",
                context.checkout_id,
                credential_type or None,
            )
            raise PaymentValidationError(
                f"Nexi requires a {_MIT_CREDENTIAL_TYPE!r} or "
                f"{_CIT_CREDENTIAL_TYPE!r} credential, got {credential_type!r}."
            )

        if not token:
            logger.warning(
                "Nexi credential token (contractId) is empty for checkout %s.",
                context.checkout_id,
            )
            raise PaymentValidationError(
                "Nexi credential token (contractId) is empty."
            )
        return credential_type, token
