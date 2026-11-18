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

"""Registry mapping UCP handler ids to PaymentHandler implementations."""

import logging

from .exceptions import PspConfigurationError, UnsupportedHandlerError
from .handlers.base import PaymentHandler
from .handlers.mock import MockPaymentHandler

logger = logging.getLogger(__name__)

class PaymentHandlerRegistry:
    """Resolves the PaymentHandler responsible for an instrument.

    Handlers registered here should mirror what the UCP profile
    advertises in payment_handlers: a single source of truth keeps
    discovery and processing consistent.
    """

    def __init__(self) -> None:
        self._handlers: dict[str, PaymentHandler] = {}

    def register(self, handler: PaymentHandler) -> None:
        """Register a handler under its handler_id."""
        self._handlers[handler.handler_id] = handler

    def resolve(self, handler_id: str | None) -> PaymentHandler:
        """Return the handler registered under handler_id.

        There is no fallback handler on purpose: an instrument asking for
        a handler that is not registered means either an unknown handler
        or a misconfigured gateway, and both must surface as an error. A
        silent fallback would approve the payment without charging anyone
        and still let the order be placed.

        Raises:
            UnsupportedHandlerError: no handler registered under that id.
        """
        if handler_id is not None and handler_id in self._handlers:
            return self._handlers[handler_id]
        raise UnsupportedHandlerError(
            f"Unsupported payment handler: {handler_id!r} "
            f"(registered: {self.handler_ids})"
        )

    @property
    def handler_ids(self) -> list[str]:
        """The handler ids currently registered."""
        return sorted(self._handlers)


def build_default_registry() -> PaymentHandlerRegistry:
    """Build the registry used by the agent.

    The mock handler is registered under its own id, so only instruments
    that ask for it explicitly get it. The Nexi-backed handlers are
    registered only when the Nexi environment is configured: a missing
    NEXI_XPAY_API_KEY must not prevent the demo from booting, but it does
    make 'nexi' and 'google_pay' fail loudly instead of being mocked.
    """
    registry = PaymentHandlerRegistry()
    registry.register(MockPaymentHandler())

    try:
        # Local imports: the Nexi modules must stay optional.
        from .handlers.google_pay import GooglePayHandler
        from .handlers.nexi import NexiHandler
        from .psp.nexi import NexiGateway, load_settings

        settings = load_settings()
        registry.register(GooglePayHandler(NexiGateway(settings)))
        # nexi charges a pre-existing MIT_UNSCHEDULED contract: the
        # instrument must carry the contractId in its credential.
        registry.register(NexiHandler(NexiGateway(settings)))
    except PspConfigurationError as exc:
        logger.warning(
            "Nexi handlers not registered (Nexi not configured): %s",
            exc.message,
        )

    logger.info("Payment handlers registered: %s", registry.handler_ids)
    return registry
