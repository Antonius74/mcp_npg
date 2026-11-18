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

"""Nexi XPay gateway integration.

Layout:
    settings.py   NexiSettings, read and validated once from env.
    client.py     Thin async HTTP transport towards the Nexi API.
    payloads.py   Pure builders for Nexi request bodies.
    responses.py  Pure parsers for Nexi responses.
    gateway.py    NexiGateway, orchestration only.
"""

from .client import NexiHttpClient, NexiResponse
from .gateway import NexiGateway
from .settings import NexiSettings, load_settings

__all__ = [
    "NexiGateway",
    "NexiHttpClient",
    "NexiResponse",
    "NexiSettings",
    "load_settings",
]
