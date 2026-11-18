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

"""Tests for the merchant registry."""

import pytest

from merchant_mcp.merchants import (
    DEFAULT_MERCHANT,
    MerchantConfig,
    MerchantRegistry,
    build_default_registry,
)
from merchant_mcp.prestashop_store import PrestaShopStore


def _dummy(handle: str) -> MerchantConfig:
    # The store is opaque to the registry, so a dummy suffices for the
    # lookup logic.
    return MerchantConfig(handle=handle, store=object())


def test_resolve_known_handle():
    registry = MerchantRegistry()
    config = _dummy("shop-a")
    registry.add(config)

    assert registry.resolve("shop-a") is config


def test_resolve_unknown_handle_raises():
    registry = MerchantRegistry()

    with pytest.raises(ValueError, match="Unknown merchant 'nope'"):
        registry.resolve("nope")


def test_checkout_index_roundtrip():
    registry = MerchantRegistry()
    config = _dummy("shop-a")
    registry.add(config)
    registry.register_checkout("chk-1", "shop-a")

    assert registry.merchant_for_checkout("chk-1") is config


def test_merchant_for_unknown_checkout_raises():
    registry = MerchantRegistry()

    with pytest.raises(ValueError, match="Unknown checkout 'chk-x'"):
        registry.merchant_for_checkout("chk-x")


def test_build_default_registry_resolves_default_merchant(monkeypatch):
    monkeypatch.setenv("PRESTASHOP_UCP_BASE", "http://shop.example")
    monkeypatch.delenv("PRESTASHOP_WS_BASE", raising=False)
    monkeypatch.delenv("PRESTASHOP_WS_KEY", raising=False)

    config = build_default_registry().resolve(DEFAULT_MERCHANT)

    assert config.handle == DEFAULT_MERCHANT
    assert isinstance(config.store, PrestaShopStore)
    assert not config.store.has_address_book


def test_build_default_registry_requires_the_shop_url(monkeypatch):
    # PRESTASHOP_WS_BASE configures the address book, never a store: without
    # PRESTASHOP_UCP_BASE there is nothing to serve, so startup fails loudly.
    monkeypatch.delenv("PRESTASHOP_UCP_BASE", raising=False)
    monkeypatch.setenv("PRESTASHOP_WS_BASE", "http://localhost:8080")

    with pytest.raises(RuntimeError, match="PRESTASHOP_UCP_BASE is required"):
        build_default_registry()
