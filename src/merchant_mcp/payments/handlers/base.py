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

"""Abstract base class for UCP payment handlers."""

import abc
from typing import ClassVar

from ..models import PaymentContext, PaymentResult


class PaymentHandler(abc.ABC):
    """Strategy interface: one implementation per UCP payment handler.

    A handler owns the protocol of its payment method (instrument
    validation, credential extraction) and delegates money movement
    to a PSP gateway. It must not contain HTTP or configuration logic.
    """

    handler_id: ClassVar[str]

    def supports(self, handler_id: str | None) -> bool:
        """Whether this handler can process instruments with handler_id."""
        return handler_id == self.handler_id

    @abc.abstractmethod
    async def process(self, context: PaymentContext) -> PaymentResult:
        """Validate the instrument and execute the payment.

        Raises:
            PaymentValidationError: malformed instrument.
            PaymentDeclinedError: the PSP declined the payment.
            ThreeDSRedirectRequired: a 3DS challenge is needed first.

        Returns:
            PaymentResult: the normalized outcome.
        """

    async def reconcile(self, context: PaymentContext) -> PaymentResult:
        """Read back the outcome of a payment already started for a checkout.

        Optional capability: only flows whose outcome arrives after the call
        that started them (3DS handoff) need it. The default refuses, so a
        handler that cannot reconcile says so instead of implying success.

        Raises:
            NotImplementedError: this handler resolves payments inline.
        """
        raise NotImplementedError(
            f"Handler {self.handler_id!r} resolves payments inline and has "
            "nothing to reconcile."
        )
