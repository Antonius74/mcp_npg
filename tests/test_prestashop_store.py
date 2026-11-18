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

"""Tests for the address-recognition additions to PrestaShopStore.

No HTTP mocking here: _complete_destinations and _resolve_address_id only
touch a raw dict / the address book, never the module's HTTP endpoint.
"""

import copy
import logging

import pytest
from ucp_sdk.models.schemas.shopping.checkout_resp import CheckoutResponse
from ucp_sdk.models.schemas.shopping.fulfillment_resp import (
    Checkout as FulfillmentCheckout,
)
from ucp_sdk.models.schemas.shopping.types.payment_instrument import (
    PaymentInstrument,
)
from ucp_sdk.models.schemas.shopping.types.postal_address import PostalAddress

from merchant_mcp.models.product_types import ItemAvailability
from merchant_mcp.prestashop_store import PrestaShopStore, _addresses_match, _normalize


class FakeAddressBook:
    """Replays canned customers/destinations, keyed by email/id_customer."""

    def __init__(
        self,
        customer: dict | None,
        destinations: list[dict],
        created_id: int = 99,
    ):
        self._customer = customer
        self._destinations = destinations
        self._created_id = created_id
        self.list_destinations_calls: list[int] = []
        self.create_address_calls: list[tuple[int, dict]] = []

    def find_registered_customer(self, email: str) -> dict | None:
        return self._customer

    def list_destinations(self, id_customer: int) -> list[dict]:
        self.list_destinations_calls.append(id_customer)
        return self._destinations

    def create_address(self, id_customer: int, addr: dict) -> int:
        self.create_address_calls.append((id_customer, addr))
        return self._created_id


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


def _store(address_book) -> PrestaShopStore:
    return PrestaShopStore("http://shop.example", address_book=address_book)


_UCP_METADATA = {"version": "2026-01-23", "capabilities": []}


# --------------------------------------------------------------- catalog


class FakeCatalogResponse:
    def raise_for_status(self):
        pass

    def json(self):
        return {
            "items": [
                {
                    "id": "1-3",
                    "title": "Test shoe",
                    "description": "Fast shoe",
                    "price": 12345,
                    "currency": "EUR",
                    "image_url": "https://shop.example/img/1.jpg",
                }
            ]
        }


class FakeCatalogClient:
    def __init__(self):
        self.calls = []

    def get(self, url, params):
        self.calls.append({"url": url, "params": params})
        return FakeCatalogResponse()


def test_search_products_passes_the_mcp_query_to_the_connector():
    store = PrestaShopStore("http://shop.example")
    client = FakeCatalogClient()
    store._client = client
    query = "SELECT * FROM `{{DB_PREFIX}}product` WHERE id_product IN (1)"

    result = store.search_products(query)

    assert client.calls == [
        {
            "url": "http://shop.example/ucp-catalog/search",
            "params": {"query": query},
        }
    ]
    assert result.results[0].product_id == "1-3"


class FakeVariantCatalogResponse:
    """A product with two axes, like the suits in the Mondokart catalog."""

    def raise_for_status(self):
        pass

    def json(self):
        return {
            "items": [
                {
                    "id": "9670",
                    "title": "Tuta",
                    "currency": "EUR",
                    "price": 17212,
                    "available_quantity": 7,
                    "options": [
                        {
                            "name": "Colore",
                            "is_color": True,
                            "values": [
                                {"label": "Giallo", "color": "#ffff00"},
                                {"label": "Rosso", "color": "#ff0000"},
                            ],
                        },
                        {
                            "name": "Taglia",
                            "is_color": False,
                            "values": [{"label": "42"}],
                        },
                    ],
                    "variants": [
                        {
                            "id": "9670-1",
                            "options": {"Colore": "Giallo", "Taglia": "42"},
                            "price": 18212,
                            "available_quantity": 7,
                        },
                        {
                            "id": "9670-2",
                            "options": {"Colore": "Rosso", "Taglia": "42"},
                            "price": 18212,
                            "available_quantity": 0,
                        },
                    ],
                }
            ]
        }


class FakeVariantCatalogClient(FakeCatalogClient):
    def get(self, url, params):
        self.calls.append({"url": url, "params": params})
        return FakeVariantCatalogResponse()


class FakeSoldOutCatalogClient(FakeCatalogClient):
    def get(self, url, params):
        self.calls.append({"url": url, "params": params})
        payload = FakeVariantCatalogResponse().json()
        for variant in payload["items"][0]["variants"]:
            variant["available_quantity"] = 0

        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return payload

        return Response()


def test_search_products_drops_products_with_no_stock_at_all():
    store = PrestaShopStore("http://shop.example")
    store._client = FakeSoldOutCatalogClient()

    # Nothing to sell, nothing to offer. Whoever asked for that id can tell
    # why it did not come back: "sold out", not "we don't carry it".
    assert store.search_products("SELECT 1").results == []


def test_search_products_maps_combinations_to_a_product_group():
    store = PrestaShopStore("http://shop.example")
    store._client = FakeVariantCatalogClient()

    group = store.search_products("SELECT 1").results[0]

    assert group.product_group_id == "9670"
    # Sold-out variants are in hasVariant too: that is the schema.org idiom,
    # where "sold out" is availability OutOfStock and "does not exist" is absent.
    assert [v.product_id for v in group.has_variant] == ["9670-1", "9670-2"]

    available, sold_out = group.has_variant
    assert available.offers.availability == ItemAvailability.IN_STOCK
    assert available.offers.inventory_level.value == "7"
    assert sold_out.offers.availability == ItemAvailability.OUT_OF_STOCK
    assert sold_out.offers.inventory_level.value == "0"

    assert available.color == "Giallo"
    assert available.size == "42"
    assert available.in_product_group_with_id == "9670"
    # additionalProperty carries the axes with their catalog names plus the
    # color code, which schema.org has nowhere else to put.
    assert {p.name: p.value for p in available.additional_property} == {
        "Colore": "Giallo",
        "Taglia": "42",
        "colorSwatchHex": "#ffff00",
    }


# --------------------------------------------------------------- _normalize


def test_normalize_collapses_case_spacing_and_punctuation():
    assert _normalize("Via  Roma, 1!") == "via roma 1"


def test_addresses_match_ignores_formatting_differences():
    a = {
        "street_address": "Via Roma 1",
        "postal_code": "20121",
        "address_locality": "Milano",
        "address_country": "IT",
    }
    b = {
        "street_address": "via roma, 1",
        "postal_code": "20121",
        "address_locality": "MILANO",
        "address_country": "it",
    }

    assert _addresses_match(a, b) is True


def test_addresses_match_false_on_any_field_difference():
    a = {
        "street_address": "Via Roma 1",
        "postal_code": "20121",
        "address_locality": "Milano",
        "address_country": "IT",
    }
    b = {**a, "postal_code": "20122"}

    assert _addresses_match(a, b) is False


# ------------------------------------------------------- _complete_destinations


def test_complete_destinations_replaces_the_single_module_destination():
    book = FakeAddressBook(
        customer={"id": "7"},
        destinations=[
            _destination(id="43"),
            _destination(id="44", address_locality="Roma"),
        ],
    )
    store = _store(book)
    data = {
        "buyer": {"email": "a@b.it"},
        "fulfillment": {"methods": [{"destinations": [{"id": "43"}]}]},
    }

    store._complete_destinations(data)

    method = data["fulfillment"]["methods"][0]
    assert [d["id"] for d in method["destinations"]] == ["43", "44"]
    assert book.list_destinations_calls == [7]


def test_complete_destinations_keeps_the_id_the_module_selected():
    book = FakeAddressBook(
        customer={"id": "7"},
        destinations=[
            _destination(id="43"),
            _destination(id="44", address_locality="Roma"),
        ],
    )
    store = _store(book)
    data = {
        "buyer": {"email": "a@b.it"},
        "fulfillment": {
            "methods": [
                {
                    "destinations": [_destination(id="44", address_locality="Roma")],
                    "selected_destination_id": "44",
                }
            ]
        },
    }

    store._complete_destinations(data)

    assert data["fulfillment"]["methods"][0]["selected_destination_id"] == "44"


def test_complete_destinations_drops_a_selection_no_longer_in_the_address_book():
    """Address deleted from the back office between two calls: the cart still
    holds it, the address book no longer lists it (filter[deleted]=0)."""
    book = FakeAddressBook(customer={"id": "7"}, destinations=[_destination(id="43")])
    store = _store(book)
    data = {
        "buyer": {"email": "a@b.it"},
        "fulfillment": {
            "methods": [
                {"destinations": [{"id": "44"}], "selected_destination_id": "44"}
            ]
        },
    }

    store._complete_destinations(data)

    assert data["fulfillment"]["methods"][0]["selected_destination_id"] is None


def test_complete_destinations_noop_without_address_book():
    store = _store(None)
    data = {
        "buyer": {"email": "a@b.it"},
        "fulfillment": {"methods": [{"destinations": [{"id": "43"}]}]},
    }

    store._complete_destinations(data)

    assert data["fulfillment"]["methods"][0]["destinations"] == [{"id": "43"}]


def test_complete_destinations_noop_without_buyer_email():
    book = FakeAddressBook(customer={"id": "7"}, destinations=[_destination()])
    store = _store(book)
    data = {"fulfillment": {"methods": [{"destinations": []}]}}

    store._complete_destinations(data)

    assert data["fulfillment"]["methods"][0]["destinations"] == []


def test_complete_destinations_noop_when_customer_not_found():
    book = FakeAddressBook(customer=None, destinations=[_destination()])
    store = _store(book)
    data = {
        "buyer": {"email": "a@b.it"},
        "fulfillment": {"methods": [{"destinations": [{"id": "43"}]}]},
    }

    store._complete_destinations(data)

    assert data["fulfillment"]["methods"][0]["destinations"] == [{"id": "43"}]


# ------------------------------------------------------- _resolve_address_id


def test_resolve_address_id_recognized_returns_the_existing_id():
    book = FakeAddressBook(customer={"id": "7"}, destinations=[_destination(id="43")])
    store = _store(book)

    result = store._resolve_address_id(_destination(id=None), {"email": "a@b.it"})

    assert result == 43
    assert book.create_address_calls == []


def test_resolve_address_id_without_a_destination_id_creates_the_new_address():
    """No destination_id means the address came from the client's new-address
    form, so it is the user's own and gets created."""
    book = FakeAddressBook(
        customer={"id": "7"}, destinations=[_destination()], created_id=99
    )
    store = _store(book)
    new_addr = _destination(id=None, street_address="Via Nuova 9", postal_code="10100")

    result = store._resolve_address_id(new_addr, {"email": "a@b.it"})

    assert result == 99
    assert book.create_address_calls == [(7, new_addr)]


def test_resolve_address_id_recognizes_the_same_address_written_differently():
    """Without confirmation, the normalized comparison is the only defense
    against duplicates: if it does not match, the address is silently created."""
    book = FakeAddressBook(
        customer={"id": "7"},
        destinations=[_destination(id="43", street_address="Via Roma 1")],
    )
    store = _store(book)

    result = store._resolve_address_id(
        _destination(id=None, street_address="  via  roma, 1 "), {"email": "a@b.it"}
    )

    assert result == 43
    assert book.create_address_calls == []


def test_resolve_address_id_noop_without_address_book():
    store = _store(None)

    result = store._resolve_address_id(_destination(id=None), {"email": "a@b.it"})

    assert result is None


def test_resolve_address_id_noop_without_buyer_email():
    book = FakeAddressBook(customer={"id": "7"}, destinations=[])
    store = _store(book)

    result = store._resolve_address_id(_destination(id=None), {})

    assert result is None


# ------------------------------------------------------ first_known_destination


def test_first_known_destination_returns_the_first_one():
    book = FakeAddressBook(
        customer={"id": "7"},
        destinations=[_destination(id="43"), _destination(id="44")],
    )
    store = _store(book)

    destination = store.first_known_destination("a@b.it")

    assert destination["id"] == "43"
    assert book.list_destinations_calls == [7]


def test_first_known_destination_none_without_address_book():
    assert PrestaShopStore("http://shop.example").first_known_destination("a@b.it") is None


def test_first_known_destination_none_when_customer_not_found():
    book = FakeAddressBook(customer=None, destinations=[_destination()])
    store = _store(book)

    assert store.first_known_destination("a@b.it") is None


def test_first_known_destination_none_without_saved_addresses():
    book = FakeAddressBook(customer={"id": "7"}, destinations=[])
    store = _store(book)

    assert store.first_known_destination("a@b.it") is None


# ------------------------------------------------------------------- _parse

CONFORMING_OPTION = {
    "id": "1",
    "title": "BRT (3-5 giorni)",
    "carrier": "BRT",
    "totals": [{"type": "total", "amount": 610}],
}


def _module_response(option: dict) -> dict:
    """The shape UcpFulfillmentService::present() produces."""
    return {
        "ucp": {"version": "2026-01-23", "capabilities": []},
        "id": "1",
        "line_items": [],
        "status": "incomplete",
        "currency": "EUR",
        "totals": [{"type": "total", "amount": 1000}],
        "links": [],
        "payment": {"handlers": []},
        "fulfillment": {
            "available_methods": [{"type": "shipping", "line_item_ids": ["1-0"]}],
            "methods": [
                {
                    "id": "shipping",
                    "type": "shipping",
                    "line_item_ids": ["1-0"],
                    "destinations": [_destination(id="43")],
                    "selected_destination_id": "43",
                    "groups": [
                        {
                            "id": "default",
                            "line_item_ids": ["1-0"],
                            "options": [option],
                            "selected_option_id": "1",
                        }
                    ],
                }
            ],
        },
    }


def _typed_store() -> PrestaShopStore:
    return PrestaShopStore("http://shop.example", checkout_type=FulfillmentCheckout)


def test_parse_uses_the_capability_type_when_the_module_is_conforming():
    checkout = _typed_store()._parse(_module_response(CONFORMING_OPTION))

    assert isinstance(checkout, FulfillmentCheckout)
    assert checkout.fulfillment.root.methods[0].selected_destination_id == "43"


def test_parse_falls_back_to_the_base_type_and_logs_when_not_conforming(caplog):
    # totals[] is required on every option: without it, the typed model
    # rejects the response.
    broken = {k: v for k, v in CONFORMING_OPTION.items() if k != "totals"}

    with caplog.at_level(logging.WARNING):
        checkout = _typed_store()._parse(_module_response(broken))

    assert not isinstance(checkout, FulfillmentCheckout)
    assert "does not conform" in caplog.text


# ------------------------------------------------------- add_delivery_address


def test_add_delivery_address_sends_only_the_resolved_id_as_destination():
    """The module uses only the id: address fields in the request would be
    dead payload."""
    book = FakeAddressBook(customer={"id": "7"}, destinations=[_destination(id="43")])
    store = _store(book)
    sent: list[dict] = []

    def fake_request(method: str, path: str, body: dict | None = None) -> dict:
        # deepcopy: add_delivery_address reuses and mutates the same dict for
        # the second PUT (shipping option auto-selection).
        if body is not None:
            sent.append(copy.deepcopy(body))
        return _module_response(CONFORMING_OPTION)

    store._request = fake_request

    store.add_delivery_address(
        "1", PostalAddress(**{k: v for k, v in _destination().items() if k != "id"})
    )

    destination = sent[0]["fulfillment"]["methods"][0]["destinations"][0]
    assert destination == {"id": "43"}
    assert sent[0]["fulfillment"]["methods"][0]["selected_destination_id"] == "43"


# ------------------------------ destination_id: select, never create


def test_resolve_address_id_with_a_destination_id_selects_and_never_creates():
    """An address picked from the card is already in the book: it is selected
    by id, without going through field comparison and without creating."""
    book = FakeAddressBook(
        customer={"id": "7"},
        destinations=[_destination(id="43"), _destination(id="44")],
    )
    store = _store(book)

    result = store._resolve_address_id(
        # Fields deliberately unlike any known address: with an id they must
        # not be looked at, let alone turned into a new address.
        _destination(id=None, street_address="Nowhere 1", postal_code="00000"),
        {"email": "a@b.it"},
        destination_id="44",
    )

    assert result == 44
    assert book.create_address_calls == []


def test_resolve_address_id_rejects_a_destination_id_not_in_the_book():
    book = FakeAddressBook(customer={"id": "7"}, destinations=[_destination(id="43")])
    store = _store(book)

    with pytest.raises(ValueError, match="unknown destination: 44"):
        store._resolve_address_id(
            _destination(id=None), {"email": "a@b.it"}, destination_id="44"
        )

    assert book.create_address_calls == []


# ----------------------- _complete_destinations with an empty address book


def test_complete_destinations_synthesizes_a_method_when_the_module_sent_none():
    """No address on the cart: the module stops at available_methods. Without
    a method the client has nowhere to render the address card, so the store
    adds the shell and leaves destinations empty for the form."""
    book = FakeAddressBook(customer={"id": "7"}, destinations=[])
    store = _store(book)
    data = {
        "buyer": {"email": "a@b.it"},
        "fulfillment": {
            "available_methods": [{"type": "shipping", "line_item_ids": ["1-0"]}]
        },
    }

    store._complete_destinations(data)

    method = data["fulfillment"]["methods"][0]
    assert method["type"] == "shipping"
    assert method["line_item_ids"] == ["1-0"]
    assert method["destinations"] == []
    assert method["selected_destination_id"] is None


def test_complete_destinations_fills_the_synthesized_method_with_the_book():
    book = FakeAddressBook(customer={"id": "7"}, destinations=[_destination(id="43")])
    store = _store(book)
    data = {
        "buyer": {"email": "a@b.it"},
        "fulfillment": {
            "available_methods": [{"type": "shipping", "line_item_ids": ["1-0"]}]
        },
    }

    store._complete_destinations(data)

    method = data["fulfillment"]["methods"][0]
    assert [d["id"] for d in method["destinations"]] == ["43"]
    # Known addresses but none applied to the cart yet: nothing is selected on
    # the user's behalf, the card asks them to pick.
    assert method["selected_destination_id"] is None


# --------------------------------------------- start_payment address gate


def _store_returning(response: dict) -> PrestaShopStore:
    store = PrestaShopStore("http://shop.example", checkout_type=FulfillmentCheckout)
    store._request = lambda method, path, body=None: response
    return store


def test_start_payment_asks_for_an_address_when_none_is_selected():
    """The gate means "the cart has an address", and a method with no
    selected destination is the shell that carries the address book, not an
    address. Getting this wrong would send an addressless cart to payment."""
    response = _module_response(CONFORMING_OPTION)
    response["buyer"] = {"email": "a@b.it"}
    response["fulfillment"] = {
        "available_methods": [{"type": "shipping", "line_item_ids": ["1-0"]}],
        "methods": [
            {
                "id": "shipping",
                "type": "shipping",
                "line_item_ids": ["1-0"],
                "destinations": [],
            }
        ],
    }

    result = _store_returning(response).start_payment("1")

    assert result == "Provide a fulfillment address"


def test_start_payment_passes_once_a_destination_is_selected():
    response = _module_response(CONFORMING_OPTION)
    response["buyer"] = {"email": "a@b.it"}

    result = _store_returning(response).start_payment("1")

    assert not isinstance(result, str)


# ------------------------------------------------------------- set_buyer


def test_set_buyer_sends_the_identity_alone():
    """line_items are left out on purpose: the module clears and re-adds every
    row when they are present, and here there is nothing to change."""
    sent: list[dict] = []

    def fake_request(method: str, path: str, body: dict | None = None) -> dict:
        sent.append({"method": method, "path": path, "body": body})
        return _module_response(CONFORMING_OPTION)

    store = _store(None)
    store._request = fake_request

    store.set_buyer("1", {"email": "a@b.it"})

    assert sent == [
        {
            "method": "PUT",
            "path": "/checkout-sessions/1",
            "body": {"buyer": {"email": "a@b.it"}},
        }
    ]


class TestPendingAuthenticationOverlay:
    """The escalation state lives in this process, not in PrestaShop.

    The module owns the checkout and knows nothing about a 3DS handoff, so
    mark_awaiting_authentication records it locally and every read overlays
    it. No HTTP here either: the overlay is a pure function on a parsed
    checkout.
    """

    def _checkout(self, **overrides) -> CheckoutResponse:
        body = {
            "ucp": _UCP_METADATA,
            "id": "24",
            "status": "ready_for_complete",
            "currency": "EUR",
            "line_items": [],
            "totals": [],
            "links": [],
            "payment": {"handlers": []},
        }
        body.update(overrides)
        return CheckoutResponse.model_validate(body)

    def _instrument(self) -> PaymentInstrument:
        return PaymentInstrument.model_validate(
            {
                "id": "pm_1",
                "handler_id": "nexi",
                "type": "card",
                "brand": "visa",
                "last_digits": "4242",
                "credential": {
                    "type": "nexi_contract_cit",
                    "token": "mondokartcit001",
                },
            }
        )

    def test_overlay_is_a_no_op_without_a_pending_authentication(self):
        store = _store(None)
        checkout = store._apply_pending_authentication(self._checkout())
        assert checkout.status == "ready_for_complete"
        assert checkout.continue_url is None

    def test_overlay_marks_status_and_continue_url(self):
        store = _store(None)
        store._pending_authentications["24"] = {
            "continue_url": "https://hosted.example/pay/abc",
            "instrument": self._instrument(),
        }

        checkout = store._apply_pending_authentication(self._checkout())

        assert checkout.status == "requires_escalation"
        assert str(checkout.continue_url).rstrip("/") == (
            "https://hosted.example/pay/abc"
        )
        assert checkout.payment.selected_instrument_id == "pm_1"
        assert checkout.payment.instruments

    def test_a_placed_order_drops_the_overlay(self):
        # The module never learns about the escalation: once it reports an
        # order, a stale overlay would push a completed checkout back into
        # requires_escalation.
        store = _store(None)
        store._pending_authentications["24"] = {
            "continue_url": "https://hosted.example/pay/abc",
            "instrument": self._instrument(),
        }

        checkout = store._apply_pending_authentication(
            self._checkout(
                status="completed",
                order={"id": "ORD-24", "permalink_url": "https://shop.example/o/24"},
            )
        )

        assert checkout.status == "completed"
        assert "24" not in store._pending_authentications
