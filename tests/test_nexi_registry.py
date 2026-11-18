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

"""Registry wiring tests for the nexi_mit handler (phase 6)."""

import pytest

from merchant_mcp.payments import build_default_registry
from merchant_mcp.payments.exceptions import UnsupportedHandlerError
from merchant_mcp.payments.handlers.nexi import NexiHandler


def _clear_settings_cache():
    from merchant_mcp.payments.psp.nexi import settings as settings_mod

    settings_mod.load_settings.cache_clear()


def test_nexi_mit_registered_when_configured(monkeypatch):
    monkeypatch.setenv("NEXI_XPAY_API_KEY", "test-key")
    _clear_settings_cache()
    try:
        registry = build_default_registry()
        assert "nexi" in registry.handler_ids
        handler = registry.resolve("nexi")
        assert isinstance(handler, NexiHandler)
    finally:
        _clear_settings_cache()


def test_nexi_mit_is_not_default(monkeypatch):
    monkeypatch.setenv("NEXI_XPAY_API_KEY", "test-key")
    _clear_settings_cache()
    try:
        registry = build_default_registry()
        # Unknown handler ids resolve neither to nexi nor to anything else.
        with pytest.raises(UnsupportedHandlerError):
            registry.resolve("something_else")
    finally:
        _clear_settings_cache()


def test_nexi_mit_absent_without_config(monkeypatch):
    monkeypatch.delenv("NEXI_XPAY_API_KEY", raising=False)
    _clear_settings_cache()
    try:
        registry = build_default_registry()
        assert "nexi" not in registry.handler_ids
        # Gateway not configured: 'nexi' must fail, not be mocked. Otherwise
        # an order could be created without any payment being collected.
        with pytest.raises(UnsupportedHandlerError):
            registry.resolve("nexi")
    finally:
        _clear_settings_cache()
