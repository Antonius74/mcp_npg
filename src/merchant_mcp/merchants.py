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

"""Merchant registry for the stateless MCP server.

Maps a ``merchant`` handle to its store, and keeps a
``checkout_id -> merchant`` index so the tools that already carry a
``checkout_id`` can recover the merchant without an explicit handle.

UCP capability negotiation is not done here: it belongs to the business
agent. This server only relays what the merchant (PrestaShop) returns.
"""

import os
from dataclasses import dataclass

from ucp_sdk.models.schemas.shopping.fulfillment_resp import (
    Checkout as FulfillmentCheckout,
)

from .prestashop_store import PrestaShopStore

DEFAULT_MERCHANT = "nexi-running-shop"


@dataclass(frozen=True)
class MerchantConfig:
    """Everything the tools need to serve one merchant."""

    handle: str
    store: PrestaShopStore


class MerchantRegistry:
    """Resolve merchant handles and track which merchant owns a checkout."""

    def __init__(self) -> None:
        self._merchants: dict[str, MerchantConfig] = {}
        self._checkout_index: dict[str, str] = {}

    def add(self, config: MerchantConfig) -> None:
        """Register a merchant configuration."""
        self._merchants[config.handle] = config

    def resolve(self, handle: str) -> MerchantConfig:
        """Return the config for a merchant handle.

        Raises:
            ValueError: If the handle is unknown.
        """
        config = self._merchants.get(handle)
        if config is None:
            raise ValueError(f"Unknown merchant '{handle}'")
        return config

    def register_checkout(self, checkout_id: str, handle: str) -> None:
        """Remember which merchant a freshly created checkout belongs to."""
        self._checkout_index[checkout_id] = handle

    def merchant_for_checkout(self, checkout_id: str) -> MerchantConfig:
        """Return the merchant that owns a checkout.

        Raises:
            ValueError: If the checkout id is not known to this server.
        """
        handle = self._checkout_index.get(checkout_id)
        if handle is None:
            raise ValueError(f"Unknown checkout '{checkout_id}'")
        return self.resolve(handle)


def _build_address_book():
    """The Webservice-backed address book, if configured.

    ``None`` when ``PRESTASHOP_WS_BASE``/``PRESTASHOP_WS_KEY`` are missing: the
    PrestaShop store still works, just without real destinations[] or address
    matching (see ``PrestaShopStore.has_address_book``).
    """
    base = os.getenv("PRESTASHOP_WS_BASE")
    key = os.getenv("PRESTASHOP_WS_KEY")
    if not base or not key:
        return None
    if base.rstrip("/").endswith("/api"):
        raise RuntimeError(
            f"PRESTASHOP_WS_BASE={base!r} ends with /api: "
            "it must be the shop root (e.g. http://localhost:8080)"
        )

    from .address_book import PsAddressBook
    from .prestashop_ws.client import WsClient

    return PsAddressBook(WsClient(base, key))


def _build_default_merchant() -> MerchantConfig:
    """Build the single merchant this server serves.

    Raises:
        RuntimeError: If PRESTASHOP_UCP_BASE is not set.
    """
    base = os.getenv("PRESTASHOP_UCP_BASE")
    if not base:
        raise RuntimeError(
            "PRESTASHOP_UCP_BASE is required: set it to the root URL of the "
            "PrestaShop shop running the ucpconnector module."
        )

    store = PrestaShopStore(
        base,
        address_book=_build_address_book(),
        # Same key as the address book: it also authenticates the module's
        # /ucp/* and /ucp-catalog/* endpoints. If missing, the client sends
        # no Authorization header and the module answers 401 at runtime
        # (not checked at startup).
        ws_key=os.getenv("PRESTASHOP_WS_KEY"),
        # Module responses are validated against the fulfillment checkout
        # type, not the base CheckoutResponse that accepts any extra: without
        # this, fulfillment conformance is not checked anywhere (see
        # PrestaShopStore._parse).
        checkout_type=FulfillmentCheckout,
    )
    return MerchantConfig(handle=DEFAULT_MERCHANT, store=store)


def build_default_registry() -> MerchantRegistry:
    """Build the registry seeded with the single default merchant."""
    registry = MerchantRegistry()
    registry.add(_build_default_merchant())
    return registry
