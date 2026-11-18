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

"""Typed exceptions for the payments package.

Two families:
    - Buyer-facing outcomes (declined, invalid instrument, 3DS redirect):
      mapped by the PaymentProcessor into a PaymentResult.
    - Operational failures (misconfiguration, PSP unreachable): these
      propagate, because they are bugs or outages, not payment outcomes.
"""

from typing import Any


class PaymentError(Exception):
    """Base class for all payment errors."""

    code: str = "PAYMENT_ERROR"

    def __init__(self, message: str, code: str | None = None):
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code


class PaymentValidationError(PaymentError):
    """The payment instrument is malformed or incomplete."""

    code = "INVALID_PAYMENT_INSTRUMENT"


class PaymentDeclinedError(PaymentError):
    """The PSP declined the payment (insufficient funds, fraud, ...)."""

    code = "PAYMENT_DECLINED"


class UnsupportedHandlerError(PaymentError):
    """No handler is registered for the instrument's handler_id."""

    code = "UNSUPPORTED_HANDLER"


class ThreeDSRedirectRequired(PaymentError):
    """The PSP requires a 3DS challenge before the payment can proceed.

    Flow-control exception: the buyer must visit redirect_url and the
    checkout completion is retried afterwards.
    """

    code = "THREE_DS_REDIRECT_REQUIRED"

    def __init__(self, redirect_url: str, message: str = "3DS challenge required"):
        super().__init__(message)
        self.redirect_url = redirect_url


class PspConfigurationError(PaymentError):
    """The PSP integration is misconfigured (missing keys, bad URLs)."""

    code = "PSP_CONFIGURATION_ERROR"


class PspUpstreamError(PaymentError):
    """The PSP returned an unexpected error response."""

    code = "PSP_UPSTREAM_ERROR"

    def __init__(self, message: str, status_code: int, payload: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload
