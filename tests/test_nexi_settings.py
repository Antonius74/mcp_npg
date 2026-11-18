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

"""Unit tests for NexiSettings."""

import pytest

from merchant_mcp.payments.exceptions import PspConfigurationError
from merchant_mcp.payments.psp.nexi.settings import NexiSettings

MINIMAL_ENV = {"NEXI_XPAY_API_KEY": "test-key-123"}


class TestNexiSettings:
    def test_minimal_env_uses_simple_defaults(self):
        settings = NexiSettings.from_env(MINIMAL_ENV)
        assert settings.environment == "TEST"
        assert settings.api_key == "test-key-123"
        assert (
            settings.api_base
            == "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1"
        )
        assert (
            settings.googlepay_endpoint
            == f"{settings.api_base}/orders/googlepay"
        )
        assert settings.mit_endpoint == f"{settings.api_base}/orders/mit"
        assert settings.googlepay_api_key == "test-key-123"
        assert settings.googlepay_enable_fallback is False
        assert settings.googlepay_capture_type == "EXPLICIT"
        assert settings.mit_capture_type == "IMPLICIT"

    def test_explicit_env_values_are_returned_as_is(self):
        settings = NexiSettings.from_env(
            {
                **MINIMAL_ENV,
                "NEXI_XPAY_ENV": "PROD",
                "NEXI_XPAY_API_BASE": "https://custom.example/api",
                "NEXI_XPAY_MERCHANT_URL": "https://shop.example",
                "NEXI_XPAY_RESULT_URL": "https://shop.example/result",
                "NEXI_XPAY_CANCEL_URL": "https://shop.example/cancel",
                "NEXI_XPAY_NOTIFICATION_URL": "https://shop.example/notify",
                "NEXI_XPAY_LANGUAGE": "ENG",
                "NEXI_XPAY_TIMEOUT_SECONDS": "45",
                "NEXI_GOOGLEPAY_ENDPOINT": "https://custom.example/googlepay",
                "NEXI_GOOGLEPAY_API_KEY": "gp-key",
                "NEXI_GOOGLEPAY_MERCHANT_ID": "merchant-1",
                "NEXI_GOOGLEPAY_TERMINAL_ID": "terminal-1",
                "NEXI_GOOGLEPAY_GATEWAY": "nexi",
                "NEXI_GOOGLEPAY_ENABLE_FALLBACK": "true",
                "NEXI_GOOGLEPAY_CAPTURE_TYPE": "implicit",
                "NEXI_MIT_ENDPOINT": "https://custom.example/mit",
                "NEXI_MIT_CAPTURE_TYPE": "explicit",
            }
        )
        assert settings.environment == "PROD"
        assert settings.api_base == "https://custom.example/api"
        assert settings.merchant_url == "https://shop.example"
        assert settings.result_url == "https://shop.example/result"
        assert settings.cancel_url == "https://shop.example/cancel"
        assert settings.notification_url == "https://shop.example/notify"
        assert settings.language == "eng"
        assert settings.timeout_seconds == 45.0
        assert settings.googlepay_endpoint == "https://custom.example/googlepay"
        assert settings.googlepay_api_key == "gp-key"
        assert settings.googlepay_merchant_id == "merchant-1"
        assert settings.googlepay_terminal_id == "terminal-1"
        assert settings.googlepay_gateway == "nexi"
        assert settings.googlepay_enable_fallback is True
        assert settings.googlepay_capture_type == "IMPLICIT"
        assert settings.mit_endpoint == "https://custom.example/mit"
        assert settings.mit_capture_type == "EXPLICIT"

    def test_googlepay_capture_type_falls_back_to_xpay_capture_type(self):
        settings = NexiSettings.from_env(
            {
                **MINIMAL_ENV,
                "NEXI_XPAY_CAPTURE_TYPE": "implicit",
            }
        )
        assert settings.googlepay_capture_type == "IMPLICIT"

    def test_notification_url_defaults_to_none(self):
        settings = NexiSettings.from_env(MINIMAL_ENV)
        assert settings.notification_url is None

    def test_missing_api_key_raises(self):
        with pytest.raises(PspConfigurationError):
            NexiSettings.from_env({})
