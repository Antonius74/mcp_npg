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

"""Domain models shared by payment handlers and PSP gateways."""

from dataclasses import dataclass
from enum import Enum
from typing import Any

from ucp_sdk.models.schemas.shopping.types.payment_instrument import (
    PaymentInstrument,
)


class PaymentStatus(str, Enum):
    """Outcome of a payment attempt."""

    APPROVED = "approved"
    DECLINED = "declined"
    # PENDING: the PSP accepted the request but the final outcome is not yet
    # known and will arrive asynchronously (e.g. Nexi operationResult=PENDING,
    # "payment in progress, notifications expected" via notificationUrl). It is
    # NOT an approval: the order must not be placed until confirmation arrives.
    PENDING = "pending"
    REQUIRES_REDIRECT = "requires_redirect"


@dataclass(frozen=True)
class PaymentContext:
    """Everything a handler needs to process one payment attempt.

    Amounts are expressed in minor units (cents), per UCP conventions.
    The checkout-related fields are optional for now: they are populated
    by the agent layer once the PSP integration needs them.
    """

    instrument: PaymentInstrument
    risk_signals: Any | None = None
    checkout_id: str | None = None
    amount: int | None = None
    currency: str | None = None
    buyer_email: str | None = None
    description: str | None = None

    @property
    def handler_id(self) -> str | None:
        """The UCP handler id declared by the instrument, if any."""
        return getattr(self.instrument.root, "handler_id", None)


@dataclass(frozen=True)
class PaymentResult:
    """Normalized outcome returned by every handler.

    psp_operation_id is the PSP-side identifier (e.g. the Nexi
    operationId) needed later for capture, refund, or reconciliation.
    """

    status: PaymentStatus
    message: str = ""
    psp_operation_id: str | None = None
    redirect_url: str | None = None
    raw_response: dict[str, Any] | None = None

    @property
    def approved(self) -> bool:
        """True when the payment was approved by the handler."""
        return self.status is PaymentStatus.APPROVED
