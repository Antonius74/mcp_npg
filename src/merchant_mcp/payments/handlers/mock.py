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

"""Mock payment handler.

Replicates the behavior of the original MockPaymentProcessor: every
payment is approved. Registered as the default handler so the existing
demo flow keeps working unchanged while real handlers are added.
"""

from ..models import PaymentContext, PaymentResult, PaymentStatus
from .base import PaymentHandler


class MockPaymentHandler(PaymentHandler):
    """Approves every payment, simulating an MPP agent call."""

    handler_id = "mock_payment_handler"

    async def process(self, context: PaymentContext) -> PaymentResult:
        """Approve the payment unconditionally."""
        del context  # Unused: the mock approves everything.
        return PaymentResult(
            status=PaymentStatus.APPROVED,
            message="Payment approved (mock).",
        )
