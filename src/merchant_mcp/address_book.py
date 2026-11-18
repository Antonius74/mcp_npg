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

"""Customer and address data read from the native PrestaShop Webservice API.

The boundary is deliberately narrow: this channel touches **only** the
``customers`` and ``addresses`` resources. Cart, delivery option and order
stay with the ``ucpconnector`` module.
"""

from __future__ import annotations

from .prestashop_ws.client import WsClient


def _flag(row: dict, name: str) -> bool:
    """Read a PrestaShop boolean: the webservice returns them as "0"/"1"."""
    return str(row.get(name, "0")) == "1"


class PsAddressBook:
    """Read registered customers and their addresses, and create new addresses."""

    def __init__(self, ws: WsClient) -> None:
        self._ws = ws
        # id -> iso_code, so the same GET is not repeated for every address
        # when list_destinations() resolves more than one.
        self._country_iso: dict[int, str] = {}
        self._state_iso: dict[int, str] = {}

    def find_registered_customer(self, email: str) -> dict | None:
        """The registered customer with this email, if any.

        "Registered" means all three: ``active``, not ``deleted``, not
        ``is_guest``. A guest has a row in ``ps_customer`` with the same email
        as a registered customer, so filtering on all three flags is not
        redundant.
        """
        for row in self._ws.list("customers", **{"filter[email]": email}):
            if (
                _flag(row, "active")
                and not _flag(row, "deleted")
                and not _flag(row, "is_guest")
            ):
                return row
        return None

    def list_addresses(self, id_customer: int) -> list[dict]:
        """The customer's addresses.

        ``filter[deleted]=0`` is not optional: PrestaShop does not delete
        addresses linked to an order, it marks them ``deleted=1``. Without the
        filter the chat would show addresses the shop considers archived.
        """
        return self._ws.list(
            "addresses",
            **{"filter[id_customer]": id_customer, "filter[deleted]": 0},
        )

    def list_destinations(self, id_customer: int) -> list[dict]:
        """The customer's addresses in flat UCP shape
        (``ShippingDestinationResponse`` extends ``PostalAddress``: the address
        fields sit next to ``id``, not nested). Resolves ``id_country`` and
        ``id_state`` to ISO codes, which the webservice does not return.
        """
        return [self._to_destination(addr) for addr in self.list_addresses(id_customer)]

    def _to_destination(self, addr: dict) -> dict:
        id_country = int(addr.get("id_country") or 0)
        id_state = int(addr.get("id_state") or 0)
        country_iso = self._country_iso_code(id_country)
        state_iso = self._state_iso_code(id_state) if id_state else None
        return {
            # str(): the webservice returns the id as a JSON integer, while
            # ShippingDestinationResponse.id is a string (the module's
            # present() already does (string) $idAddress). Without it the
            # response does not validate against the fulfillment capability.
            "id": str(addr["id"]),
            "first_name": addr.get("firstname") or "",
            "last_name": addr.get("lastname") or "",
            "street_address": addr.get("address1") or "",
            "extended_address": addr.get("address2") or None,
            "address_locality": addr.get("city") or "",
            "address_region": state_iso,
            "postal_code": addr.get("postcode") or "",
            "address_country": country_iso,
            "phone_number": addr.get("phone") or None,
        }

    def _country_iso_code(self, id_country: int) -> str:
        if id_country not in self._country_iso:
            self._country_iso[id_country] = self._ws.get("countries", id_country)[
                "iso_code"
            ]
        return self._country_iso[id_country]

    def _state_iso_code(self, id_state: int) -> str:
        if id_state not in self._state_iso:
            self._state_iso[id_state] = self._ws.get("states", id_state)["iso_code"]
        return self._state_iso[id_state]

    def create_address(self, id_customer: int, addr: dict) -> int:
        """Create an address from UCP fields and return its ``id_address``."""
        iso = addr.get("address_country") or ""
        countries = self._ws.list("countries", **{"filter[iso_code]": iso})
        if not countries:
            raise ValueError(f"unsupported country: {iso}")
        id_country = int(countries[0]["id"])

        id_state = 0
        region = addr.get("address_region")
        if region:
            states = self._ws.list(
                "states",
                **{"filter[iso_code]": region, "filter[id_country]": id_country},
            )
            id_state = int(states[0]["id"]) if states else 0

        city = addr.get("address_locality") or ""
        return self._ws.create(
            "addresses",
            "address",
            {
                "id_customer": id_customer,
                "id_country": id_country,
                "id_state": id_state,
                # PrestaShop requires an alias and UCP has no such field: the
                # city keeps the address recognizable in the back-office
                # address book.
                "alias": city[:32] or "UCP",
                "firstname": addr.get("first_name") or "UCP",
                "lastname": addr.get("last_name") or "Buyer",
                "address1": addr.get("street_address") or "",
                "address2": addr.get("extended_address") or "",
                "postcode": addr.get("postal_code") or "",
                "city": city,
                "phone": addr.get("phone_number") or "",
            },
        )
