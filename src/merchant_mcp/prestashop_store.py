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

"""Store backed by a PrestaShop UCP merchant (ucpconnector module).

Every operation is delegated to the PrestaShop shop over UCP REST.
Configured by PRESTASHOP_UCP_BASE (e.g. http://localhost:8080).
"""

import logging
import os
import re
import uuid
from typing import Any

import httpx
from pydantic import AnyUrl, ValidationError

from ucp_sdk.models.schemas.shopping.checkout_resp import CheckoutResponse

from .address_book import PsAddressBook
from .models.product_types import (
    ItemAvailability,
    Product,
    ProductGroup,
    ProductResults,
)

logger = logging.getLogger(__name__)

DEMO_BUYER_EMAIL = os.getenv("UCP_DEMO_BUYER_EMAIL", "agent-buyer@example.com")

_MATCH_FIELDS = ("street_address", "postal_code", "address_locality", "address_country")


def _normalize(value: str | None) -> str:
    """Lowercase, collapse whitespace, strip punctuation, so that the same
    street written two different ways compares equal."""
    value = (value or "").strip().lower()
    value = re.sub(r"[^\w\s]", "", value)
    return re.sub(r"\s+", " ", value)


def _addresses_match(a: dict, b: dict) -> bool:
    return all(_normalize(a.get(f)) == _normalize(b.get(f)) for f in _MATCH_FIELDS)


# ------------------------------------------------------------------ catalog

_PIECES = "C62"  # UN/CEFACT unit code for "pieces"

# Attribute groups that map to schema.org `size`. The Mondokart catalog uses
# five attribute groups: "Colore" is detected via is_color, "Taglia" (suits)
# and "Misura" (helmets) are sizes, "Tipo" and "Personalizzata?" are neither.
# Matching is by name rather than "the only non-color axis", because on a
# Colore + Personalizzata? product that rule would yield size="SI".
# Unrecognized axes are not lost: additionalProperty carries all of them.
_SIZE_AXES = frozenset({"taglia", "misura"})


def _axes(item: dict) -> tuple[str | None, str | None, dict[str, str]]:
    """Color axis name, size axis name, and the label -> hex swatch map."""
    color_axis: str | None = None
    size_axis: str | None = None
    swatches: dict[str, str] = {}
    for option in item.get("options") or []:
        name = str(option.get("name") or "")
        if option.get("is_color"):
            if color_axis is None:
                color_axis = name
                swatches = {
                    value["label"]: value["color"]
                    for value in option.get("values") or []
                    if value.get("color")
                }
        elif size_axis is None and name.strip().lower() in _SIZE_AXES:
            size_axis = name
    return color_axis, size_axis, swatches


def _has_stock(item: dict) -> bool:
    """Whether the product can be bought right now.

    A product whose combinations are all out of stock is not offered: the
    agent would have nothing to sell and the card would show a disabled
    button. The difference between "out of stock" and "does not exist" is not
    lost, because the tool receives `product_ids`: the caller sees which ids
    did not come back.

    Missing quantity = outdated connector module: do not filter, since the
    stock is unknown.
    """
    variants = item.get("variants")
    if variants:
        return any(int(v.get("available_quantity") or 0) > 0 for v in variants)
    quantity = item.get("available_quantity")
    return quantity is None or int(quantity) > 0


def _offer(price_minor: int, currency: str, quantity: int | None) -> dict[str, Any]:
    offer: dict[str, Any] = {
        "@type": "Offer",
        "price": f"{price_minor / 100.0:.2f}",
        "priceCurrency": currency,
    }
    # Missing key = outdated connector module: better no inventoryLevel than
    # an invented zero, which the agent would read as "out of stock".
    if quantity is not None:
        quantity = int(quantity)
        offer["availability"] = (
            ItemAvailability.IN_STOCK.value
            if quantity > 0
            else ItemAvailability.OUT_OF_STOCK.value
        )
        offer["inventoryLevel"] = {
            "@type": "QuantitativeValue",
            "value": str(quantity),
            "unitCode": _PIECES,
        }
    return offer


def _variant(
    item: dict,
    variant: dict,
    color_axis: str | None,
    size_axis: str | None,
    swatches: dict[str, str],
) -> dict[str, Any]:
    """A PrestaShop combination as a schema.org Product."""
    options: dict[str, str] = variant.get("options") or {}

    properties = [
        {"@type": "PropertyValue", "name": name, "value": value}
        for name, value in options.items()
    ]
    color = options.get(color_axis) if color_axis else None
    if color and color in swatches:
        # schema.org has no property for a color code: it goes through
        # additionalProperty, the intended extension mechanism.
        properties.append({
            "@type": "PropertyValue",
            "name": "colorSwatchHex",
            "value": swatches[color],
        })

    labels = " ".join(options.values())
    payload: dict[str, Any] = {
        "@type": "Product",
        "productID": variant["id"],
        # `reference` is not used as sku: in the dataset two different
        # combinations can share it (9670-20748 and 9670-20749).
        "sku": variant["id"],
        "name": f"{item['title']} - {labels}" if labels else item["title"],
        "offers": _offer(
            variant["price"],
            item.get("currency", "EUR"),
            variant.get("available_quantity"),
        ),
        "inProductGroupWithID": str(item["id"]),
        "additionalProperty": properties,
    }
    if color:
        payload["color"] = color
    size = options.get(size_axis) if size_axis else None
    if size:
        payload["size"] = size
    return payload


class UcpRequestError(Exception):
    """Application error from the UCP module, carrying the merchant's text.

    ``raise_for_status`` would produce "Client error '400 Bad Request' for url
    ...", and that string is what FastMCP hands to the model: it says nothing
    useful. Instead this carries the ``content`` of the UCP envelope (e.g. the
    remaining stock), so the agent can explain it to the user.
    """

    def __init__(self, message: str, status_code: int):
        super().__init__(message)
        self.status_code = status_code


def _ucp_error_text(response: httpx.Response) -> str:
    """Messages from the UCP envelope, falling back to the HTTP status."""
    try:
        messages = response.json().get("messages") or []
        contents = [m.get("content") for m in messages if m.get("content")]
    except ValueError:
        contents = []
    return "; ".join(contents) or f"UCP request failed with status {response.status_code}"


def _instrument_payload(
    instrument: Any, psp_operation_id: str | None
) -> dict[str, Any]:
    """Serialize the UCP instrument for the complete call to PrestaShop.

    The PSP operation id travels as an instrument field: the spec lets a
    handler extend the base schema with its own fields, so no non-standard
    field is needed in the complete body.
    """
    payload = getattr(instrument, "root", instrument)
    payload = payload.model_dump(mode="json", exclude_none=True)
    if psp_operation_id:
        payload["psp_operation_id"] = psp_operation_id

    return payload


# PaymentHandlerResponse (ucp_sdk) requires spec/config_schema/instrument_schemas,
# which the PrestaShop merchant does not emit. They are filled in by handler id,
# with a generic ucp.dev fallback, so the response validates against
# CheckoutResponse.
_GENERIC_SPEC = "https://ucp.dev/2026-01-23/schemas/shopping/payment_handler.json"
_GENERIC_CONFIG_SCHEMA = "https://ucp.dev/2026-01-23/schemas/shopping/types/config.json"
_GENERIC_INSTRUMENT_SCHEMAS = [
    "https://ucp.dev/2026-01-23/schemas/shopping/types/card_payment_instrument.json"
]
_HANDLER_SCHEMAS: dict[str, dict[str, Any]] = {
    "google_pay": {
        "spec": "https://pay.google.com/gp/p/ucp/2026-01-23/",
        "config_schema": "https://pay.google.com/gp/p/ucp/2026-01-23/schemas/config.json",
        "instrument_schemas": [
            "https://pay.google.com/gp/p/ucp/2026-01-23/schemas/card_payment_instrument.json"
        ],
    },
    "nexi": {
        "spec": "https://developer.nexi.it/it/api/post-orders-mit",
        "config_schema": _GENERIC_CONFIG_SCHEMA,
        "instrument_schemas": _GENERIC_INSTRUMENT_SCHEMAS,
    },
}


def _complete_payment_handlers(data: dict) -> None:
    """Fill in, in place, the handler fields the UCP schema requires but the
    merchant does not emit, without overwriting fields already present."""
    for handler in (data.get("payment") or {}).get("handlers") or []:
        defaults = _HANDLER_SCHEMAS.get(handler.get("id"), {})
        handler.setdefault("spec", defaults.get("spec", _GENERIC_SPEC))
        handler.setdefault(
            "config_schema", defaults.get("config_schema", _GENERIC_CONFIG_SCHEMA)
        )
        handler.setdefault(
            "instrument_schemas",
            defaults.get("instrument_schemas", _GENERIC_INSTRUMENT_SCHEMAS),
        )


class PrestaShopStore:
    """Facade over the PrestaShop UCP endpoints."""

    def __init__(
        self,
        base_url: str,
        address_book: PsAddressBook | None = None,
        ws_key: str | None = None,
        checkout_type: type[CheckoutResponse] | None = None,
    ):
        self._base = base_url.rstrip("/")
        self._endpoint = self._base + "/ucp"
        self._payment_operations: dict[str, str] = {}
        # Escalation state lives HERE and not in PrestaShop. The module owns
        # the checkout and knows nothing about a 3DS handoff, so the state is
        # kept locally and overlaid on every read -- the same shape as
        # _payment_operations above. Consequence: it does not survive a
        # restart of this process, which is acceptable for the demo.
        self._pending_authentications: dict[str, dict[str, Any]] = {}
        # The module's /ucp/* and /ucp-catalog/* endpoints are protected by the
        # same webservice key. Set on the client rather than in _headers(),
        # because search_products calls self._client.get() bypassing _headers().
        self._client = httpx.Client(timeout=15, auth=(ws_key, "") if ws_key else None)
        # None = address book not configured (PRESTASHOP_WS_BASE/KEY missing):
        # destinations[] stays whatever the module sends, and
        # add_delivery_address always creates a new address.
        self._address_book = address_book
        # Type used to validate module responses (FulfillmentCheckout in
        # production), else the base CheckoutResponse. See _parse.
        self._checkout_type = checkout_type or CheckoutResponse

    @property
    def has_address_book(self) -> bool:
        """True if the address book (PRESTASHOP_WS_BASE/KEY) is configured.

        Used by server.py to know whether it can rely on the customer's real
        addresses instead of the demo auto-fill.
        """
        return self._address_book is not None

    def first_known_destination(self, email: str) -> dict | None:
        """The first saved address of the customer with this email.

        Used by ``server._apply_known_address`` on the first pass with no
        address on the cart: the module needs a REAL address (not a demo
        placeholder) to compute shipping costs. From there
        ``_complete_destinations`` shows all the customer's addresses to
        choose from.

        None if the address book is not configured, the customer is not
        registered, or has no saved addresses.
        """
        if self._address_book is None:
            return None
        customer = self._address_book.find_registered_customer(email)
        if customer is None:
            return None
        destinations = self._address_book.list_destinations(int(customer["id"]))
        return destinations[0] if destinations else None

    # ------------------------------------------------------------ http

    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "Request-Id": str(uuid.uuid4()),
            "Request-Signature": "agent",
            "Idempotency-Key": str(uuid.uuid4()),
        }

    def _request(self, method: str, path: str, body: dict | None = None) -> dict:
        r = self._client.request(
            method, f"{self._endpoint}{path}", json=body, headers=self._headers()
        )
        if r.status_code >= 400:
            logger.error("UCP %s %s -> %s: %s", method, path, r.status_code, r.text)
            raise UcpRequestError(_ucp_error_text(r), r.status_code)
        return r.json()

    def _parse(self, data: dict) -> CheckoutResponse:
        """Validate the module response against the configured checkout type.

        The base CheckoutResponse has ``extra="allow"``: on its own it would
        accept any ``fulfillment`` block, conformant or not. The typed model
        surfaces non-conformance; falling back to the base type keeps the
        checkout from blocking, but leaves the issue in the logs.
        """
        _complete_payment_handlers(data)
        self._complete_destinations(data)
        try:
            return self._checkout_type.model_validate(data)
        except ValidationError as e:
            # A summary rather than exc_info: a response with several
            # destinations produces dozens of errors (one per union variant)
            # and the full traceback, repeated on every call, makes the log
            # unreadable exactly when it is needed.
            errors = "; ".join(
                f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}"
                for err in e.errors()[:5]
            )
            logger.warning(
                "response does not conform to %s (%d errors), "
                "falling back to base CheckoutResponse: %s",
                self._checkout_type.__name__,
                len(e.errors()),
                errors,
            )
            return CheckoutResponse.model_validate(data)

    def _complete_destinations(self, data: dict) -> None:
        """Replace the module's destinations with the customer's real address
        book, so the user picks among THEIR addresses instead of only seeing
        the one already on the cart.

        No effect if the address book is not configured, or if the cart has no
        buyer yet (the webservice id_customer is derived from the email).
        """
        if self._address_book is None:
            return
        email = (data.get("buyer") or {}).get("email")
        if not email:
            return
        customer = self._address_book.find_registered_customer(email)
        if customer is None:
            return
        destinations = self._address_book.list_destinations(int(customer["id"]))

        ff = data.get("fulfillment") or {}
        methods = ff.get("methods") or []
        if not methods:
            # No method at all means the cart has no delivery address yet, so
            # the module emitted available_methods and stopped. The client
            # renders the address card off methods[0].destinations, so without
            # this shell a customer with an empty address book has nowhere to
            # enter one and the checkout dead-ends -- which is what used to
            # push the model into inventing an address. line_item_ids come
            # from available_methods: nothing here is fabricated.
            available = (ff.get("available_methods") or [{}])[0]
            methods = [
                {
                    "id": "shipping",
                    "type": "shipping",
                    "line_item_ids": available.get("line_item_ids") or [],
                }
            ]
            ff["methods"] = methods
            data["fulfillment"] = ff

        # An empty address book is no longer an early exit: destinations=[]
        # is what tells the client to offer the "new address" form only.
        method = methods[0]
        # The module's destination id is the id_address, the same id space as
        # the address book: the selection is preserved by comparing ids, not
        # by re-matching the address fields.
        current_id = str(method.get("selected_destination_id") or "")
        method["destinations"] = destinations
        method["selected_destination_id"] = (
            current_id
            if any(str(d["id"]) == current_id for d in destinations)
            else None
        )

    # ------------------------------------------------------ payment ops

    def record_payment_operation(self, checkout_id: str, operation_id: str) -> None:
        self._payment_operations[checkout_id] = operation_id

    def get_payment_operation(self, checkout_id: str) -> str | None:
        return self._payment_operations.get(checkout_id)

    def mark_awaiting_authentication(
        self, checkout_id: str, *, continue_url: str, instrument: Any
    ) -> CheckoutResponse:
        """Park the checkout while the buyer authenticates with the issuer.

        This store is a facade over PrestaShop, so there is nothing to mutate
        in place: the escalation is recorded locally and applied to every
        subsequent read by _apply_pending_authentication.

        No order is placed: the authorization outcome is read back from the
        PSP later, never from the buyer's browser.
        """
        checkout = self.get_checkout(checkout_id)
        if checkout is None:
            raise ValueError(f"Checkout with ID {checkout_id} not found")

        self._pending_authentications[checkout_id] = {
            "continue_url": continue_url,
            "instrument": instrument,
        }
        return self._apply_pending_authentication(checkout)

    def clear_pending_authentication(self, checkout_id: str) -> None:
        """Drop the escalation overlay once the payment has been resolved.

        After this the checkout is again whatever PrestaShop says it is, which
        for a refused payment is exactly what we want: payable with another
        card.
        """
        self._pending_authentications.pop(checkout_id, None)

    def _apply_pending_authentication(
        self, checkout: CheckoutResponse
    ) -> CheckoutResponse:
        """Overlay a recorded escalation onto a checkout read from the module."""
        pending = self._pending_authentications.get(str(checkout.id))
        if pending is None:
            return checkout

        # The module never learns about the escalation, so once it reports a
        # placed order the overlay is stale: dropping it here stops a completed
        # checkout from being pushed back into requires_escalation.
        if checkout.order is not None or checkout.status == "completed":
            self._pending_authentications.pop(str(checkout.id), None)
            return checkout

        instrument = pending["instrument"]
        checkout.payment.selected_instrument_id = instrument.root.id
        checkout.payment.instruments = [instrument]
        checkout.status = "requires_escalation"
        checkout.continue_url = AnyUrl(pending["continue_url"])
        return checkout

    # ---------------------------------------------------------- catalog

    def search_products(
        self,
        query: str,
        max_price: float | None = None,
        min_price: float | None = None,
        limit: int = 5,
    ) -> ProductResults:
        """Catalog results in schema.org shape.

        A product with combinations becomes a ``ProductGroup`` and each
        combination a ``Product`` inside ``hasVariant``, including the
        out-of-stock ones: this is the schema.org idiom, where "out of stock"
        is a variant with ``offers.availability`` set to OutOfStock and "does
        not exist" is a missing variant. Only ``variants[].productID`` can be
        bought; the module rejects the group id
        (UcpCheckoutService::parseLineItems).

        A product without combinations stays a flat ``Product``. A fully
        out-of-stock product is not returned at all: see ``_has_stock``.
        """
        r = self._client.get(
            f"{self._base}/ucp-catalog/search",
            params={"query": query},
        )
        r.raise_for_status()
        results: list[Any] = []
        for item in r.json().get("items", []):
            # The price filter stays at product level: `item["price"]` is the
            # minimum across purchasable variants, i.e. the "starting from".
            price = item["price"] / 100.0
            if max_price is not None and price > max_price:
                continue
            if min_price is not None and price < min_price:
                continue
            if not _has_stock(item):
                continue

            variants = item.get("variants")
            if not variants:
                results.append(
                    Product.model_validate(
                        {
                            "@type": "Product",
                            "productID": str(item["id"]),
                            "sku": str(item["id"]),
                            "name": item["title"],
                            "description": item.get("description") or None,
                            "image": item.get("image_url"),
                            "offers": _offer(
                                item["price"],
                                item.get("currency", "EUR"),
                                item.get("available_quantity"),
                            ),
                        }
                    )
                )
                continue

            color_axis, size_axis, swatches = _axes(item)
            results.append(
                ProductGroup.model_validate(
                    {
                        "@type": "ProductGroup",
                        "productGroupID": str(item["id"]),
                        "name": item["title"],
                        "description": item.get("description") or None,
                        "image": item.get("image_url"),
                        "hasVariant": [
                            _variant(item, variant, color_axis, size_axis, swatches)
                            for variant in variants
                        ],
                    }
                )
            )
        return ProductResults(results=results[:limit])

    # --------------------------------------------------------- checkout

    def _line_items_of(self, checkout: CheckoutResponse) -> dict[str, int]:
        """Current quantities keyed by UCP item id."""
        return {
            li["item"]["id"]: li["quantity"]
            for li in (checkout.model_dump().get("line_items") or [])
        }

    def _put_line_items(self, checkout_id: str, items: dict[str, int]) -> CheckoutResponse:
        body = {
            "currency": "EUR",
            "id": checkout_id,
            "line_items": [
                {"item": {"id": pid}, "quantity": qty}
                for pid, qty in items.items()
                if qty > 0
            ],
            "payment": {},
        }
        return self._parse(self._request("PUT", f"/checkout-sessions/{checkout_id}", body))

    def add_to_checkout(
        self,
        product_id: str,
        quantity: int,
        checkout_id: str | None = None,
        size: str | None = None,
    ) -> CheckoutResponse:
        del size  # handled by the merchant (the item id encodes the variant)
        if checkout_id is None:
            body = {
                "currency": "EUR",
                "line_items": [{"item": {"id": product_id}, "quantity": quantity}],
                "payment": {},
            }
            return self._parse(self._request("POST", "/checkout-sessions", body))

        current = self.get_checkout(checkout_id)
        items = self._line_items_of(current)
        items[product_id] = items.get(product_id, 0) + quantity
        return self._put_line_items(checkout_id, items)

    def get_checkout(self, checkout_id: str) -> CheckoutResponse | None:
        try:
            return self._apply_pending_authentication(
                self._parse(self._request("GET", f"/checkout-sessions/{checkout_id}"))
            )
        except UcpRequestError as e:
            if e.status_code == 404:
                return None
            raise

    def remove_from_checkout(self, checkout_id: str, product_id: str) -> CheckoutResponse:
        items = self._line_items_of(self.get_checkout(checkout_id))
        items.pop(product_id, None)
        return self._put_line_items(checkout_id, items)

    def update_checkout(
        self, checkout_id: str, product_id: str, quantity: int
    ) -> CheckoutResponse:
        items = self._line_items_of(self.get_checkout(checkout_id))
        items[product_id] = quantity
        return self._put_line_items(checkout_id, items)

    # ------------------------------------------------------- fulfillment

    _COUNTRY_NAMES = {
        "italia": "IT", "italy": "IT", "france": "FR", "francia": "FR",
        "germania": "DE", "germany": "DE", "spagna": "ES", "spain": "ES",
        "regno unito": "GB", "united kingdom": "GB", "uk": "GB",
        "stati uniti": "US", "united states": "US", "usa": "US",
    }

    def _normalize_country(self, value: str | None) -> str:
        """The LLM often passes the country name ("Italia") instead of the ISO code."""
        v = (value or "").strip()
        if len(v) == 2:
            return v.upper()
        return self._COUNTRY_NAMES.get(v.lower(), os.getenv("UCP_DEFAULT_COUNTRY", "IT"))

    def _resolve_address_id(
        self,
        addr: dict,
        buyer: dict[str, str],
        destination_id: str | None = None,
    ) -> int | None:
        """Resolve the chosen address to a real ``id_address``.

        ``destination_id`` tells which of two cases applies, and whether
        creating an address is allowed:

          - set: the user picked an address already in the address book. It
            is checked to belong to this customer and used. **Never create**:
            an id not found in the address book is an error, not an
            invitation to fabricate a new address.
          - empty: the address comes from the client's "new address" form, so
            the user typed it and it is created. If it matches one already in
            the address book, that one is reused (``_addresses_match``), so
            the form does not produce duplicates.

        The distinction exists because creation used to be unconditional:
        any unrecognized address was silently created, and values invented by
        the LLM ended up in the address book as real addresses. The "address
        fields without id" path is legitimate only because the agent rejects
        calls that do not originate from a user choice.

        Returns ``None`` when the address book is not configured: the caller
        falls back to the ``"home"`` placeholder (unchanged behavior for
        stores without an address book).
        """
        if self._address_book is None or not buyer.get("email"):
            return None
        customer = self._address_book.find_registered_customer(buyer["email"])
        if customer is None:
            return None
        id_customer = int(customer["id"])
        destinations = self._address_book.list_destinations(id_customer)

        if destination_id:
            known = next(
                (d for d in destinations if str(d["id"]) == str(destination_id)), None
            )
            if known is None:
                raise ValueError(f"unknown destination: {destination_id}")
            return int(known["id"])

        match = next((d for d in destinations if _addresses_match(d, addr)), None)
        if match is not None:
            return int(match["id"])

        return self._address_book.create_address(id_customer, addr)

    def set_buyer(self, checkout_id: str, buyer: dict[str, str]) -> CheckoutResponse:
        """Persist the buyer identity alone, with no address.

        The module applies each block of the body independently, so a PUT
        carrying only ``buyer`` resolves the customer and leaves cart and
        fulfillment untouched -- line_items are deliberately left out, since
        sending them would clear and re-add every row for nothing.

        Needed for the customer whose address book is empty: the address book
        is keyed off the email on the checkout, so until the buyer is stored
        the client cannot be shown the address card where the user enters
        their first address.
        """
        return self._parse(
            self._request("PUT", f"/checkout-sessions/{checkout_id}", {"buyer": buyer})
        )

    def add_delivery_address(
        self,
        checkout_id: str,
        address: Any,
        buyer: dict[str, str] | None = None,
        destination_id: str | None = None,
    ) -> CheckoutResponse:
        """Write address and buyer to the PrestaShop checkout session.

        This is the only place where the buyer is actually persisted on this
        store: the PUT passes it to the ucpconnector module, where applyBuyer
        resolves or creates the customer. Writing it on the returned DTO would
        be useless, since it is rebuilt on every REST call.

        ``destination_id``: the id of the address the user picked from the
        address book, if any. With the id the address is just selected;
        without it, the fields come from the new-address form and a new
        address is created. See ``_resolve_address_id``.
        """
        current = self.get_checkout(checkout_id)
        if current is None:
            raise ValueError(f"Checkout with ID {checkout_id} not found")

        addr = address.model_dump(exclude_none=True)
        addr["address_country"] = self._normalize_country(addr.get("address_country"))
        buyer = buyer or current.model_dump().get("buyer") or {
            "email": DEMO_BUYER_EMAIL,
            "first_name": addr.get("first_name", "Agent"),
            "last_name": addr.get("last_name", "Buyer"),
        }

        resolved = self._resolve_address_id(addr, buyer, destination_id)
        # None (no address book) -> "home" placeholder, the module creates the
        # address. int -> real id, existing or just created.
        dest_id = str(resolved) if resolved is not None else "home"

        body = {
            "currency": current.currency,
            "id": checkout_id,
            "line_items": [
                {"item": {"id": pid}, "quantity": qty}
                for pid, qty in self._line_items_of(current).items()
            ],
            "payment": {},
            "buyer": buyer,
            "fulfillment": {
                "methods": [
                    {
                        "type": "shipping",
                        "destinations": [{"id": dest_id}],
                        "selected_destination_id": dest_id,
                    }
                ]
            },
        }
        checkout = self._parse(
            self._request("PUT", f"/checkout-sessions/{checkout_id}", body)
        )

        # Auto-select the first shipping option.
        data = checkout.model_dump()
        methods = (data.get("fulfillment") or {}).get("methods") or []
        options = (methods[0].get("groups") or [{}])[0].get("options", []) if methods else []
        if options:
            body["fulfillment"] = {
                "methods": [
                    {
                        "type": "shipping",
                        "groups": [
                            {"id": "default", "selected_option_id": options[0]["id"]}
                        ],
                    }
                ]
            }
            checkout = self._parse(
                self._request("PUT", f"/checkout-sessions/{checkout_id}", body)
            )
        return checkout

    # ----------------------------------------------------------- payment

    def start_payment(self, checkout_id: str) -> CheckoutResponse | str:
        checkout = self.get_checkout(checkout_id)
        if checkout is None:
            raise ValueError(f"Checkout with ID {checkout_id} not found")
        if checkout.status == "ready_for_complete":
            return checkout

        data = checkout.model_dump()
        messages = []
        if not data.get("buyer"):
            messages.append("Provide a buyer email address")
        # The presence of a method is not the same thing as the presence of an
        # address: _complete_destinations synthesizes a method to carry the
        # address book to the client, and that shell has no destination
        # selected. selected_destination_id is the id_address on the cart, so
        # it is the condition this gate actually means.
        methods = (data.get("fulfillment") or {}).get("methods") or []
        if not methods or not methods[0].get("selected_destination_id"):
            messages.append("Provide a fulfillment address")
        return "\n".join(messages) if messages else checkout

    def place_order(
        self,
        checkout_id: str,
        *,
        instrument: Any,
        psp_operation_id: str | None = None,
    ) -> CheckoutResponse:
        """Complete on the merchant: PrestaShop creates the order.

        The payment has already been charged by the PaymentHandler before
        reaching this point, so the complete call carries the instrument that
        actually paid (not a placeholder), and the PrestaShop order is created
        with the real method, brand and last digits.

        Args:
            checkout_id: The checkout session to complete.
            instrument: The UCP PaymentInstrument just charged.
            psp_operation_id: The PSP operation id, propagated as a
                handler-specific instrument field (PaymentInstrument allows
                extra fields) so PrestaShop stores it as transaction_id.
        """
        checkout = self._parse(
            self._request(
                "POST",
                f"/checkout-sessions/{checkout_id}/complete",
                {
                    "payment_data": _instrument_payload(
                        instrument, psp_operation_id
                    )
                },
            )
        )
        return checkout
