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

"""Demo defaults used by the merchant tools."""

# Demo shortcut: when True, start_payment fills missing buyer and
# delivery details with the placeholders below instead of asking the
# user, so the flow jumps straight to the payment phase.
DEMO_AUTO_FILL_CUSTOMER_DETAILS = True
DEMO_BUYER_EMAIL = "demo.buyer@example.com"
DEMO_DELIVERY_ADDRESS = {
    "first_name": "Demo",
    "last_name": "Buyer",
    "street_address": "Via Roma 1",
    "address_locality": "Milano",
    "address_region": "MI",
    "postal_code": "20121",
    "address_country": "IT",
}
