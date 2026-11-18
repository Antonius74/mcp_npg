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

"""Simple Nexi settings loaded from environment variables."""

import os
from dataclasses import dataclass
from functools import lru_cache
from typing import Mapping

from ...exceptions import PspConfigurationError

_DEFAULT_API_BASE = (
    "https://xpaysandbox.nexigroup.com/api/phoenix-0.0/psp/api/v1"
)


@dataclass(frozen=True, slots=True)
class NexiSettings:
    environment: str
    api_key: str
    api_base: str
    merchant_url: str
    result_url: str
    cancel_url: str
    notification_url: str | None
    language: str
    timeout_seconds: float
    googlepay_endpoint: str
    googlepay_api_key: str
    googlepay_merchant_id: str
    googlepay_terminal_id: str
    googlepay_gateway: str
    googlepay_enable_fallback: bool
    googlepay_capture_type: str
    mit_endpoint: str = ""
    mit_capture_type: str = "IMPLICIT"
    hpp_endpoint: str = ""
    cit_capture_type: str = "IMPLICIT"
    cit_exemptions: str = "CHALLENGE_REQUESTED"
    cit_customer_id: str = ""

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "NexiSettings":
        env = os.environ if env is None else env

        def get(name: str, default: str = "") -> str:
            return (env.get(name) or default).strip()

        api_key = get("NEXI_XPAY_API_KEY")
        if not api_key:
            raise PspConfigurationError("NEXI_XPAY_API_KEY is required.")

        api_base = get("NEXI_XPAY_API_BASE", _DEFAULT_API_BASE).rstrip("/")
        merchant_url = get("NEXI_XPAY_MERCHANT_URL", "https://example.com")

        return cls(
            environment=get("NEXI_XPAY_ENV", "TEST"),
            api_key=api_key,
            api_base=api_base,
            merchant_url=merchant_url,
            result_url=get("NEXI_XPAY_RESULT_URL", f"{merchant_url}/nexi/result"),
            cancel_url=get("NEXI_XPAY_CANCEL_URL", f"{merchant_url}/nexi/cancel"),
            notification_url=get("NEXI_XPAY_NOTIFICATION_URL") or None,
            language=get("NEXI_XPAY_LANGUAGE", "ita").lower(),
            timeout_seconds=float(get("NEXI_XPAY_TIMEOUT_SECONDS", "30")),
            googlepay_endpoint=get(
                "NEXI_GOOGLEPAY_ENDPOINT", f"{api_base}/orders/googlepay"
            ),
            googlepay_api_key=get("NEXI_GOOGLEPAY_API_KEY") or api_key,
            googlepay_merchant_id=get("NEXI_GOOGLEPAY_MERCHANT_ID", "999999990"),
            googlepay_terminal_id=get("NEXI_GOOGLEPAY_TERMINAL_ID", "0000999"),
            googlepay_gateway=get("NEXI_GOOGLEPAY_GATEWAY", "nexigtw"),
            googlepay_enable_fallback=(
                get("NEXI_GOOGLEPAY_ENABLE_FALLBACK", "false").lower() == "true"
            ),
            googlepay_capture_type=get(
                "NEXI_GOOGLEPAY_CAPTURE_TYPE",
                get("NEXI_XPAY_CAPTURE_TYPE", "EXPLICIT"),
            ).upper(),
            mit_endpoint=get("NEXI_MIT_ENDPOINT", f"{api_base}/orders/mit"),
            mit_capture_type=get("NEXI_MIT_CAPTURE_TYPE", "IMPLICIT").upper(),
            hpp_endpoint=get("NEXI_HPP_ENDPOINT", f"{api_base}/orders/hpp"),
            cit_capture_type=get("NEXI_CIT_CAPTURE_TYPE", "IMPLICIT").upper(),
            # CHALLENGE_REQUESTED is the default on purpose: the point of the
            # CIT flow is to show the SCA happening. NO_PREFERENCE is the
            # realistic setting, but a missing env var must not silently turn
            # the challenge off.
            cit_exemptions=get(
                "NEXI_CIT_EXEMPTIONS", "CHALLENGE_REQUESTED"
            ).upper(),
            # Optional: the customerId the CIT contract was created under.
            # Omitted from the payload when empty.
            cit_customer_id=get("NEXI_CIT_CUSTOMER_ID"),
        )


@lru_cache(maxsize=1)
def load_settings() -> NexiSettings:
    return NexiSettings.from_env()
