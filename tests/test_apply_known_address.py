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

"""Tests for server._apply_known_address: the cold-start fix so a signed-in
customer's own address (not a demo placeholder) is used the first time
start_payment fails, letting the address-recognition machinery in
PrestaShopStore take over from there.
"""

from types import SimpleNamespace

from merchant_mcp.server import _apply_known_address


class FakeStore:
    """Records add_delivery_address and set_buyer; replays a canned destination."""

    def __init__(self, destination: dict | None):
        self._destination = destination
        self.add_delivery_address_calls: list[tuple[str, dict, dict, str]] = []
        self.set_buyer_calls: list[tuple[str, dict]] = []

    def first_known_destination(self, email: str) -> dict | None:
        return self._destination

    def add_delivery_address(
        self, checkout_id, address, buyer=None, destination_id=None
    ):
        self.add_delivery_address_calls.append(
            (checkout_id, address, buyer, destination_id)
        )

    def set_buyer(self, checkout_id, buyer):
        self.set_buyer_calls.append((checkout_id, buyer))


def _destination(**overrides) -> dict:
    row = {
        "id": "43",
        "first_name": "Mario",
        "last_name": "Rossi",
        "street_address": "Via Roma 1",
        "extended_address": None,
        "address_locality": "Milano",
        "address_region": "MI",
        "postal_code": "20121",
        "address_country": "IT",
        "phone_number": None,
    }
    row.update(overrides)
    return row


def _checkout(fulfillment=None):
    return SimpleNamespace(fulfillment=fulfillment)


def test_uses_the_first_known_destination():
    store = FakeStore(_destination())

    _apply_known_address(store, "chk-1", _checkout(), {"email": "a@b.it"})

    assert len(store.add_delivery_address_calls) == 1
    checkout_id, address, buyer, destination_id = store.add_delivery_address_calls[0]
    assert checkout_id == "chk-1"
    assert address.street_address == "Via Roma 1"
    assert buyer == {"email": "a@b.it"}
    # The id travels with the fields: this address is already in the book, so
    # the store has to select it and can never create a second copy.
    assert destination_id == "43"


def test_noop_without_buyer_email():
    store = FakeStore(_destination())

    _apply_known_address(store, "chk-1", _checkout(), None)

    assert store.add_delivery_address_calls == []


def test_noop_when_the_cart_already_has_a_selected_destination():
    store = FakeStore(_destination())

    _apply_known_address(
        store,
        "chk-1",
        _checkout(fulfillment={"methods": [{"selected_destination_id": "43"}]}),
        {"email": "a@b.it"},
    )

    assert store.add_delivery_address_calls == []


def test_applies_the_address_when_the_method_carries_no_selection():
    """A method with no selected destination is the shell the store adds to
    carry the address book to the client, not an address on the cart: the
    known address still has to be applied, or the cold start never happens."""
    store = FakeStore(_destination())

    _apply_known_address(
        store,
        "chk-1",
        _checkout(fulfillment={"methods": [{"destinations": []}]}),
        {"email": "a@b.it"},
    )

    assert len(store.add_delivery_address_calls) == 1


def test_stores_the_buyer_when_the_address_book_is_empty():
    """No address on file: the buyer is persisted so the checkout carries an
    email, which is what lets the client show the (empty) address card. No
    address is invented on the customer's behalf."""
    store = FakeStore(None)

    _apply_known_address(store, "chk-1", _checkout(), {"email": "a@b.it"})

    assert store.add_delivery_address_calls == []
    assert store.set_buyer_calls == [("chk-1", {"email": "a@b.it"})]
