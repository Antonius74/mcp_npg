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

"""Payment processing package.

Layout:
    models.py       Domain models (PaymentContext, PaymentResult, PaymentStatus).
    exceptions.py   Typed payment errors.
    registry.py     Maps handler_id -> PaymentHandler.
    processor.py    Entry point used by the agent layer.
    handlers/       One module per UCP payment handler.
    psp/            One package per payment service provider gateway.
"""

from .exceptions import (
    PaymentDeclinedError,
    PaymentError,
    PaymentValidationError,
    PspConfigurationError,
    PspUpstreamError,
    ThreeDSRedirectRequired,
    UnsupportedHandlerError,
)
from .models import PaymentContext, PaymentResult, PaymentStatus
from .processor import PaymentProcessor
from .registry import PaymentHandlerRegistry, build_default_registry

__all__ = [
    "PaymentContext",
    "PaymentDeclinedError",
    "PaymentError",
    "PaymentHandlerRegistry",
    "PaymentProcessor",
    "PaymentResult",
    "PaymentStatus",
    "PaymentValidationError",
    "PspConfigurationError",
    "PspUpstreamError",
    "ThreeDSRedirectRequired",
    "UnsupportedHandlerError",
    "build_default_registry",
]
