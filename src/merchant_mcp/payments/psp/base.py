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

"""Abstract base class for PSP gateways."""

import abc
from typing import Any

from ..models import PaymentContext, PaymentResult


class PspGateway(abc.ABC):
    """Strategy interface: one implementation per payment service provider.

    A gateway owns the PSP-specific API protocol (endpoints, payloads,
    error codes) and exposes provider-neutral operations to handlers.
    It must not contain UCP instrument validation, which belongs to the
    PaymentHandler layer.
    """

    @abc.abstractmethod
    async def pay_with_google_pay(
        self,
        context: PaymentContext,
        googlepay_payment_data: dict[str, Any],
    ) -> PaymentResult:
        """Charge a Google Pay token through the PSP.

        Args:
            context: The payment context (amount, currency, buyer).
            googlepay_payment_data: The Google Pay PaymentData object,
                extracted from the UCP instrument by the handler.

        Raises:
            PaymentDeclinedError: the PSP declined the payment.
            ThreeDSRedirectRequired: a 3DS challenge is needed first.
            PspUpstreamError: the PSP returned an unexpected error.

        Returns:
            PaymentResult: the normalized outcome.
        """

    async def pay_with_mit(
        self,
        context: PaymentContext,
        contract_id: str,
    ) -> PaymentResult:
        """Charge a stored merchant-initiated contract through the PSP.

        Optional capability: PSPs that support merchant-initiated
        transactions (MIT) override this. The default refuses, so a gateway
        that does not support MIT fails loudly instead of charging silently.

        Args:
            context: The payment context (amount, currency, buyer).
            contract_id: The PSP-side identifier of the stored contract,
                extracted from the UCP instrument by the handler.

        Raises:
            NotImplementedError: the PSP gateway does not support MIT.
        """
        raise NotImplementedError(
            "This PSP gateway does not support merchant-initiated payments."
        )

    async def pay_with_cit(
        self,
        context: PaymentContext,
        contract_id: str,
    ) -> PaymentResult:
        """Charge a stored customer-initiated contract through the PSP.

        Optional capability, twin of pay_with_mit. The cardholder is present
        and must authenticate, so implementations are expected to return a
        REQUIRES_REDIRECT result rather than an approval. The default refuses,
        so a gateway that does not support CIT fails loudly.

        Args:
            context: The payment context (amount, currency, buyer).
            contract_id: The PSP-side identifier of the stored contract,
                extracted from the UCP instrument by the handler.

        Raises:
            NotImplementedError: the PSP gateway does not support CIT.
        """
        raise NotImplementedError(
            "This PSP gateway does not support customer-initiated payments."
        )

    async def get_order_status(self, context: PaymentContext) -> PaymentResult:
        """Read back the authoritative outcome of a payment from the PSP.

        Optional capability, needed by any flow whose outcome arrives after
        the call that started it (3DS, redirects). The buyer's browser is
        never the source of truth: this is.

        Args:
            context: The payment context; the checkout id identifies the order.

        Raises:
            NotImplementedError: the PSP gateway cannot read an order back.
        """
        raise NotImplementedError(
            "This PSP gateway cannot read an order status back."
        )
