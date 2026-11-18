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

"""Tests for PsAddressBook, with the webservice transport faked."""

import pytest

from merchant_mcp.address_book import PsAddressBook


class FakeWs:
    """Records the calls and replays canned rows keyed by resource."""

    def __init__(
        self,
        rows: dict[str, list[dict]],
        created_id: int = 99,
        gets: dict[tuple[str, object], dict] | None = None,
    ):
        self._rows = rows
        self._created_id = created_id
        self._gets = gets or {}
        self.list_calls: list[tuple[str, dict]] = []
        self.get_calls: list[tuple[str, object]] = []
        self.created: tuple[str, str, dict] | None = None

    def list(self, resource: str, **params) -> list[dict]:
        self.list_calls.append((resource, params))
        return self._rows.get(resource, [])

    def get(self, resource: str, id_resource, **params) -> dict:
        self.get_calls.append((resource, id_resource))
        return self._gets[(resource, id_resource)]

    def create(self, resource: str, node: str, fields: dict) -> int:
        self.created = (resource, node, fields)
        return self._created_id


def _customer(**overrides) -> dict:
    row = {"id": "7", "active": "1", "deleted": "0", "is_guest": "0"}
    row.update(overrides)
    return row


def _address() -> dict:
    return {
        "first_name": "Mario",
        "last_name": "Rossi",
        "street_address": "Via Roma 1",
        "extended_address": "Scala B",
        "address_locality": "Milano",
        "address_region": "MI",
        "postal_code": "20121",
        "address_country": "IT",
        "phone_number": "0212345",
    }


# ------------------------------------------------------- find_registered_customer


def test_find_registered_customer_returns_the_row():
    ws = FakeWs({"customers": [_customer()]})

    found = PsAddressBook(ws).find_registered_customer("a@b.it")

    assert found["id"] == "7"
    assert ws.list_calls == [("customers", {"filter[email]": "a@b.it"})]


@pytest.mark.parametrize(
    "overrides",
    [
        {"active": "0"},
        {"deleted": "1"},
        {"is_guest": "1"},
    ],
    ids=["inactive", "deleted", "guest"],
)
def test_find_registered_customer_rejects_non_registered(overrides):
    ws = FakeWs({"customers": [_customer(**overrides)]})

    assert PsAddressBook(ws).find_registered_customer("a@b.it") is None


def test_find_registered_customer_skips_the_guest_row():
    # Same email can have both a guest row and a registered one.
    ws = FakeWs({"customers": [_customer(id="5", is_guest="1"), _customer(id="7")]})

    found = PsAddressBook(ws).find_registered_customer("a@b.it")

    assert found["id"] == "7"


def test_find_registered_customer_returns_none_when_absent():
    assert PsAddressBook(FakeWs({})).find_registered_customer("a@b.it") is None


# ------------------------------------------------------------------ list_addresses


def test_list_addresses_filters_out_the_archived_ones():
    ws = FakeWs({"addresses": [{"id": "3"}]})

    rows = PsAddressBook(ws).list_addresses(7)

    assert rows == [{"id": "3"}]
    assert ws.list_calls == [
        ("addresses", {"filter[id_customer]": 7, "filter[deleted]": 0})
    ]


# --------------------------------------------------------------- list_destinations


def _ps_address(**overrides) -> dict:
    row = {
        "id": "43",
        "firstname": "Mario",
        "lastname": "Rossi",
        "address1": "Via Roma 1",
        "address2": "Scala B",
        "city": "Milano",
        "postcode": "20121",
        "id_country": "10",
        "id_state": "183",
        "phone": "0212345",
    }
    row.update(overrides)
    return row


def test_list_destinations_stringifies_the_id_the_webservice_returns_as_int():
    """The webservice returns ``id`` as a JSON integer, but
    ShippingDestinationResponse.id is a string: without the conversion the
    response does not validate against the fulfillment capability."""
    ws = FakeWs(
        {"addresses": [_ps_address(id=43)]},
        gets={
            ("countries", 10): {"iso_code": "IT"},
            ("states", 183): {"iso_code": "MI"},
        },
    )

    destinations = PsAddressBook(ws).list_destinations(7)

    assert destinations[0]["id"] == "43"


def test_list_destinations_resolves_country_and_state_to_iso():
    ws = FakeWs(
        {"addresses": [_ps_address()]},
        gets={
            ("countries", 10): {"iso_code": "IT"},
            ("states", 183): {"iso_code": "MI"},
        },
    )

    destinations = PsAddressBook(ws).list_destinations(7)

    assert destinations == [
        {
            "id": "43",
            "first_name": "Mario",
            "last_name": "Rossi",
            "street_address": "Via Roma 1",
            "extended_address": "Scala B",
            "address_locality": "Milano",
            "address_region": "MI",
            "postal_code": "20121",
            "address_country": "IT",
            "phone_number": "0212345",
        }
    ]


def test_list_destinations_skips_state_lookup_without_one():
    ws = FakeWs(
        {"addresses": [_ps_address(id_state="0")]},
        gets={("countries", 10): {"iso_code": "IT"}},
    )

    destinations = PsAddressBook(ws).list_destinations(7)

    assert destinations[0]["address_region"] is None
    assert ("states", 0) not in ws.get_calls


def test_list_destinations_caches_the_same_country_and_state():
    ws = FakeWs(
        {"addresses": [_ps_address(id="43"), _ps_address(id="44")]},
        gets={
            ("countries", 10): {"iso_code": "IT"},
            ("states", 183): {"iso_code": "MI"},
        },
    )

    PsAddressBook(ws).list_destinations(7)

    assert ws.get_calls == [("countries", 10), ("states", 183)]


# ----------------------------------------------------------------- create_address


def test_create_address_resolves_country_and_state():
    ws = FakeWs({"countries": [{"id": "10"}], "states": [{"id": "42"}]}, created_id=123)

    id_address = PsAddressBook(ws).create_address(7, _address())

    assert id_address == 123
    resource, node, fields = ws.created
    assert (resource, node) == ("addresses", "address")
    assert fields["id_customer"] == 7
    assert fields["id_country"] == 10
    assert fields["id_state"] == 42
    assert fields["address1"] == "Via Roma 1"
    assert fields["address2"] == "Scala B"
    assert fields["postcode"] == "20121"
    assert fields["city"] == "Milano"
    assert fields["phone"] == "0212345"
    assert ws.list_calls[0] == ("countries", {"filter[iso_code]": "IT"})
    assert ws.list_calls[1] == (
        "states",
        {"filter[iso_code]": "MI", "filter[id_country]": 10},
    )


def test_create_address_uses_the_city_as_alias():
    ws = FakeWs({"countries": [{"id": "10"}], "states": []})

    PsAddressBook(ws).create_address(7, _address())

    assert ws.created[2]["alias"] == "Milano"


def test_create_address_falls_back_when_the_city_is_missing():
    ws = FakeWs({"countries": [{"id": "10"}], "states": []})
    addr = _address() | {"address_locality": ""}

    PsAddressBook(ws).create_address(7, addr)

    assert ws.created[2]["alias"] == "UCP"


def test_create_address_leaves_the_state_unset_when_unknown():
    ws = FakeWs({"countries": [{"id": "10"}], "states": []})

    PsAddressBook(ws).create_address(7, _address())

    assert ws.created[2]["id_state"] == 0


def test_create_address_skips_the_state_lookup_without_a_region():
    ws = FakeWs({"countries": [{"id": "10"}]})
    addr = _address() | {"address_region": ""}

    PsAddressBook(ws).create_address(7, addr)

    assert [resource for resource, _ in ws.list_calls] == ["countries"]


def test_create_address_rejects_an_unknown_country():
    ws = FakeWs({"countries": []})

    with pytest.raises(ValueError, match="unsupported country: ZZ"):
        PsAddressBook(ws).create_address(7, _address() | {"address_country": "ZZ"})
