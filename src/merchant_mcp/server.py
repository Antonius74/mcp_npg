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

"""FastMCP server exposing the UCP merchant tools.

Tools return typed UCP/Pydantic models so FastMCP emits ``structuredContent``.
complete_checkout is a merchant capability: it receives the payment instrument
as an explicit argument and runs the (private) PaymentProcessor server-side.
The PSP integration (Nexi handlers, 3DS, webhook, secrets) stays internal and
is never exposed as a tool.
"""

import logging

from mcp.server.fastmcp import FastMCP
from ucp_sdk.models.schemas.shopping.checkout_resp import CheckoutResponse
# Tools that may also ask for more information are annotated with a UNION,
# and there FastMCP serializes according to the declared model, DROPPING extra
# fields: with CheckoutResponse (where ``fulfillment`` is an extra) the
# destinations block would never reach the client, and the in-chat address
# picker would not appear. FulfillmentCheckout declares it as a field, so it
# survives. With a single (non-union) annotation the problem does not arise.
from ucp_sdk.models.schemas.shopping.fulfillment_resp import (
    Checkout as FulfillmentCheckout,
)
from ucp_sdk.models.schemas.shopping.types.payment_instrument import PaymentInstrument
from ucp_sdk.models.schemas.shopping.types.postal_address import PostalAddress

from .constants import (
    DEMO_AUTO_FILL_CUSTOMER_DETAILS,
    DEMO_BUYER_EMAIL,
    DEMO_DELIVERY_ADDRESS,
)
from ucp_sdk.models.schemas.shopping.types.message import Message
from ucp_sdk.models.schemas.shopping.types.message_error import MessageError

from .models.product_types import ProductResults
from .payments import PaymentProcessor
from .payments.exceptions import PspUpstreamError
from .payments import build_default_registry as build_payment_registry
from .npg_gateway import register_npg_gateway_tools
from .payments.models import PaymentStatus
from .prestashop_store import PrestaShopStore
from .merchants import MerchantRegistry, build_default_registry
from .results import (
    CompleteCheckoutError,
    CompleteCheckoutPending,
    CompleteCheckoutRedirect,
    CompleteCheckoutResult,
    CompleteCheckoutSuccess,
    RequiresMoreInfo,
)


logger = logging.getLogger(__name__)


_PRODUCT_ID_LIMIT = 20


def _catalog_query_for_product_ids(product_ids: list[str]) -> str:
    """Build the fixed PrestaShop catalog query for selected product ids."""
    ids: list[int] = []
    for raw_id in product_ids:
        raw = str(raw_id).strip()
        if not raw.isdigit():
            raise ValueError(f"Invalid product id: {raw_id!r}")
        product_id = int(raw)
        if product_id <= 0:
            raise ValueError(f"Invalid product id: {raw_id!r}")
        if product_id not in ids:
            ids.append(product_id)
        if len(ids) >= _PRODUCT_ID_LIMIT:
            break

    if not ids:
        raise ValueError("product_ids must contain at least one product id")

    id_list = ", ".join(str(product_id) for product_id in ids)
    return (
        "SELECT p.`id_product`, pl.`name`, pl.`description_short`, "
        "pl.`link_rewrite` "
        "FROM `{{DB_PREFIX}}product` p "
        "JOIN `{{DB_PREFIX}}product_lang` pl "
        "ON pl.`id_product` = p.`id_product` "
        "AND pl.`id_lang` = {{ID_LANG}} "
        "WHERE p.`active` = 1 "
        f"AND p.`id_product` IN ({id_list}) "
        f"ORDER BY FIELD(p.`id_product`, {id_list}) "
        f"LIMIT {_PRODUCT_ID_LIMIT}"
    )


def _checkout_total_amount(checkout) -> int | None:
    """Return the checkout grand total in minor units, if computed."""
    for total in checkout.totals or []:
        if total.type == "total":
            return total.amount
    return None


def _apply_known_address(
    store: PrestaShopStore,
    checkout_id: str,
    checkout: CheckoutResponse,
    buyer: dict | None,
) -> None:
    """First pass with the address book connected: no demo placeholder, the
    authenticated customer's first REAL address is used, so the module
    actually computes shipping costs and ``start_payment`` can succeed.
    ``_complete_destinations`` then shows all the customer's addresses, so
    the user can pick a different one.

    Without an authenticated email there is nothing to do. With an empty
    address book only the buyer is persisted: no address is invented, and the
    address card reaches the client empty so the user fills it in.
    """
    if not buyer or not buyer.get("email"):
        return
    ff = getattr(checkout, "fulfillment", None)
    ff_data = ff if isinstance(ff, dict) or ff is None else ff.model_dump()
    # A method on its own no longer means the address is applied: the store
    # synthesizes one to carry the address book to the client. What says the
    # cart has an address is selected_destination_id.
    methods = (ff_data or {}).get("methods") or []
    if methods and methods[0].get("selected_destination_id"):
        return
    destination = store.first_known_destination(buyer["email"])
    if destination is None:
        # Customer with an empty address book. Store the buyer anyway: the
        # address book is looked up by the email on the checkout, so this is
        # what makes the client show the address card, where the user adds
        # the first address themselves. Nothing is invented on their behalf.
        store.set_buyer(checkout_id, buyer)
        return
    address = {k: v for k, v in destination.items() if k != "id"}
    # The id travels alongside the fields: this address is already in the
    # customer's book, so it has to be selected, never recognised by field
    # comparison and never created again.
    store.add_delivery_address(
        checkout_id,
        PostalAddress(**address),
        buyer=buyer,
        destination_id=destination["id"],
    )


def _apply_demo_customer_details(
    store: PrestaShopStore, checkout_id: str, buyer: dict | None = None
) -> None:
    """Fill missing buyer and delivery details.

    ``buyer`` is the authenticated identity (email/first_name/last_name);
    when missing, the demo placeholders are used. The store persists the
    buyer inside add_delivery_address: writing it on the object returned by
    get_checkout would be useless, because the store rebuilds the DTO on every
    REST call.

    The shipping address stays the demo one (a Google ID token carries no
    postal address), but first and last name are the real ones.

    With the address book connected (``PsAddressBook``) the demo auto-fill
    does not run: it delegates to ``_apply_known_address``, which uses a real
    customer address instead of a placeholder.
    """
    checkout = store.get_checkout(checkout_id)
    if checkout is None:
        return

    if store.has_address_book:
        _apply_known_address(store, checkout_id, checkout, buyer)
        return

    buyer = buyer or {
        "email": DEMO_BUYER_EMAIL,
        "first_name": DEMO_DELIVERY_ADDRESS["first_name"],
        "last_name": DEMO_DELIVERY_ADDRESS["last_name"],
    }
    address = dict(DEMO_DELIVERY_ADDRESS)
    if buyer.get("first_name"):
        address["first_name"] = buyer["first_name"]
    if buyer.get("last_name"):
        address["last_name"] = buyer["last_name"]

    ff = getattr(checkout, "fulfillment", None)
    ff_data = ff if isinstance(ff, dict) or ff is None else ff.model_dump()
    if not ff_data or not ff_data.get("methods"):
        store.add_delivery_address(
            checkout_id, PostalAddress(**address), buyer=buyer
        )


def _start_payment(
    store: PrestaShopStore, checkout_id: str, buyer: dict | None = None
) -> FulfillmentCheckout | RequiresMoreInfo:
    """Move the checkout to the payment phase, mirroring the ADK tool.

    With DEMO_AUTO_FILL_CUSTOMER_DETAILS on, missing details are filled with
    demo placeholders and the check is retried once.
    """
    result = store.start_payment(checkout_id)

    if isinstance(result, str) and DEMO_AUTO_FILL_CUSTOMER_DETAILS:
        _apply_demo_customer_details(store, checkout_id, buyer)
        result = store.start_payment(checkout_id)

    if isinstance(result, str):
        # The checkout travels with the refusal: it carries the address card
        # the user has to act on. Saying only "provide an address", with no
        # state for the client to render, is what used to leave the model
        # with nothing to do but invent one.
        return RequiresMoreInfo(
            message=result, checkout=store.get_checkout(checkout_id)
        )
    return result


def _with_payment_error(checkout, message: str):
    """Attach a recoverable payment error the buyer is expected to act on.

    severity requires_buyer_input, because the useful next move is picking
    another card, not retrying the same one.
    """
    error = Message(
        root=MessageError(
            type="error",
            code="payment_declined",
            content=message or "The payment was not authorized.",
            content_type="plain",
            severity="requires_buyer_input",
        )
    )
    checkout.messages = [*(checkout.messages or []), error]
    return checkout


def build_server(
    registry: MerchantRegistry | None = None,
    payment_processor: PaymentProcessor | None = None,
) -> FastMCP:
    """Build the merchant MCP server with the 8 tools registered."""
    registry = registry or build_default_registry()
    payment_processor = payment_processor or PaymentProcessor(build_payment_registry())
    mcp = FastMCP("ucp-merchant")
    logger.info("[MCP-SERVER] building ucp-merchant server (8 tools)")

    @mcp.tool()
    def search_shopping_catalog(
        merchant: str,
        product_ids: list[str],
        max_price: float | None = None,
        min_price: float | None = None,
    ) -> ProductResults:
        """Return catalog products matching the provided product ids.

        A product with variants comes back as a ProductGroup: ``hasVariant``
        holds one Product per combination, each with its own productID, price
        and ``offers.inventoryLevel``. Combinations that are out of stock are
        included, with ``availability`` OutOfStock; a combination missing from
        the list does not exist. Only a variant productID can be passed to
        ``add_to_checkout`` — the productGroupID is not purchasable.

        A product whose combinations are all out of stock is not returned at
        all: an id you asked for and did not get back exists but cannot be
        bought right now.
        """
        logger.info(
            "[MCP-SERVER] search_shopping_catalog merchant=%s product_ids=%s",
            merchant,
            product_ids,
        )
        store = registry.resolve(merchant).store
        query = _catalog_query_for_product_ids(product_ids)
        return store.search_products(
            query, max_price=max_price, min_price=min_price
        )

    @mcp.tool()
    def add_to_checkout(
        product_id: str,
        quantity: int = 1,
        checkout_id: str | None = None,
        size: str | None = None,
        merchant: str | None = None,
    ) -> CheckoutResponse:
        """Add a product to the checkout, creating it on the first call.

        ``product_id`` must be a purchasable id. For a product with variants
        that is a ``hasVariant[].productID``, not the ``productGroupID``, which
        the merchant rejects. ``size`` is ignored: the chosen variant is
        already encoded in the id.

        ``merchant`` is required only when creating a checkout (no
        ``checkout_id``); otherwise the merchant is derived from the id.
        """
        logger.info(
            "[MCP-SERVER] add_to_checkout product_id=%s qty=%s checkout_id=%s merchant=%s",
            product_id, quantity, checkout_id, merchant,
        )
        try:
            if checkout_id:
                config = registry.merchant_for_checkout(checkout_id)
            elif merchant:
                config = registry.resolve(merchant)
            else:
                raise ValueError("merchant is required when creating a checkout")

            checkout = config.store.add_to_checkout(
                product_id, quantity, checkout_id, size
            )
            if not checkout_id:
                registry.register_checkout(checkout.id, config.handle)
            return checkout
        except Exception:
            logger.exception("[MCP-SERVER] add_to_checkout FAILED")
            raise

    @mcp.tool()
    def remove_from_checkout(checkout_id: str, product_id: str) -> CheckoutResponse:
        """Remove a product from the checkout."""
        logger.info(
            "[MCP-SERVER] remove_from_checkout checkout_id=%s product_id=%s",
            checkout_id, product_id,
        )
        store = registry.merchant_for_checkout(checkout_id).store
        return store.remove_from_checkout(checkout_id, product_id)

    @mcp.tool()
    def update_checkout(
        checkout_id: str, product_id: str, quantity: int
    ) -> CheckoutResponse:
        """Update the quantity of a product in the checkout."""
        logger.info(
            "[MCP-SERVER] update_checkout checkout_id=%s product_id=%s qty=%s",
            checkout_id, product_id, quantity,
        )
        store = registry.merchant_for_checkout(checkout_id).store
        return store.update_checkout(checkout_id, product_id, quantity)

    async def _resolve_pending_authentication(store, checkout_id, checkout):
        """Settle a checkout parked in requires_escalation, if Nexi has spoken.

        This is the ONLY place an authorization outcome enters the system, and
        it comes from the PSP -- never from the buyer's browser coming back.
        Lazy on purpose: this process denies unsigned requests by design
        (s2s_auth), so it exposes no webhook endpoint for the PSP to call. The
        cost is that nothing resolves until someone reads the checkout.

        Returns the checkout as it stands after the attempt: completed with an
        order, payable again with a message explaining the refusal, or
        untouched while the buyer is still authenticating.
        """
        if checkout.status != "requires_escalation":
            return checkout
        # Idempotency: an order already placed is never placed twice, whatever
        # a stale escalation state says.
        if checkout.order is not None:
            return checkout

        instruments = checkout.payment.instruments or []
        if not instruments:
            logger.warning(
                "[MCP-SERVER] checkout %s is escalated with no instrument; "
                "leaving it alone",
                checkout_id,
            )
            return checkout

        instrument = instruments[0]
        try:
            result = await payment_processor.reconcile_payment(
                instrument, checkout_id=checkout_id
            )
        except (PspUpstreamError, NotImplementedError) as exc:
            # A read that fails must not break the checkout nor unblock it.
            logger.warning(
                "[MCP-SERVER] could not read the payment status of checkout "
                "%s: %s",
                checkout_id,
                exc,
            )
            return checkout

        logger.info(
            "[MCP-SERVER] checkout %s reconciled to status=%s",
            checkout_id, result.status.value,
        )

        if result.status is PaymentStatus.APPROVED:
            if result.psp_operation_id:
                store.record_payment_operation(checkout_id, result.psp_operation_id)
            store.clear_pending_authentication(checkout_id)
            return store.place_order(
                checkout_id,
                instrument=instrument,
                psp_operation_id=result.psp_operation_id,
            )

        if result.status is PaymentStatus.DECLINED:
            store.clear_pending_authentication(checkout_id)
            settled = store.get_checkout(checkout_id) or checkout
            return _with_payment_error(settled, result.message)

        # PENDING: the buyer has not finished authenticating. The checkout
        # stays escalated and keeps its continue_url.
        return checkout

    @mcp.tool()
    async def get_checkout(checkout_id: str) -> CheckoutResponse:
        """Retrieve a checkout by its id."""
        logger.info("[MCP-SERVER] get_checkout checkout_id=%s", checkout_id)
        store = registry.merchant_for_checkout(checkout_id).store
        checkout = store.get_checkout(checkout_id)
        if checkout is None:
            raise ValueError(f"Checkout '{checkout_id}' not found")
        return await _resolve_pending_authentication(store, checkout_id, checkout)

    @mcp.tool()
    def update_customer_details(
        checkout_id: str,
        first_name: str | None = None,
        last_name: str | None = None,
        street_address: str | None = None,
        address_locality: str | None = None,
        address_region: str | None = None,
        postal_code: str | None = None,
        address_country: str | None = None,
        extended_address: str | None = None,
        email: str | None = None,
        destination_id: str | None = None,
    ) -> FulfillmentCheckout | RequiresMoreInfo:
        """Apply the delivery address the user picked, then start payment.

        Call this with the checkout_id ONLY, right after the user has picked an
        address on the address card or added a new one there. Every address
        field is filled in out of band from that choice: they are optional here
        exactly so that no address value ever has to come from you.
        """
        logger.info(
            "[MCP-SERVER] update_customer_details checkout_id=%s email_set=%s",
            checkout_id, bool(email),
        )
        store = registry.merchant_for_checkout(checkout_id).store
        if not street_address:
            # Nothing was filled in, so no address was picked. Refuse instead
            # of assembling one out of whatever else arrived. The consumer
            # already blocks these calls; this server enforces the same rule
            # rather than trusting its caller to behave.
            logger.info(
                "[MCP-SERVER] update_customer_details refused: no address supplied"
            )
            return RequiresMoreInfo(
                message=(
                    "No delivery address has been picked. Ask the user to"
                    " choose one on the address card, or to add a new one"
                    " there."
                ),
                checkout=store.get_checkout(checkout_id),
            )
        address = PostalAddress(
            street_address=street_address,
            extended_address=extended_address,
            address_locality=address_locality,
            address_region=address_region,
            # No default country here: an address the user did not state a
            # country for used to silently become a US one. Left unset, the
            # store falls back to UCP_DEFAULT_COUNTRY.
            address_country=address_country,
            postal_code=postal_code,
            first_name=first_name,
            last_name=last_name,
        )
        buyer = (
            {"email": email, "first_name": first_name, "last_name": last_name}
            if email
            else None
        )
        # destination_id decides between selection and creation inside
        # add_delivery_address: with an id the address is already in the
        # address book, without one it comes from the user's "new address" form.
        store.add_delivery_address(
            checkout_id, address, buyer=buyer, destination_id=destination_id
        )
        # Mirror the ADK tool: start payment once details are added.
        return _start_payment(store, checkout_id, buyer)

    @mcp.tool()
    def start_payment(
        checkout_id: str, buyer: dict | None = None
    ) -> FulfillmentCheckout | RequiresMoreInfo:
        """Move the checkout to the payment phase.

        ``buyer`` must not be produced by the model: as with the payment
        instrument of complete_checkout, the ADK consumer injects it out of
        band with the authenticated identity, overwriting any value.
        """
        logger.info(
            "[MCP-SERVER] start_payment checkout_id=%s buyer=%s",
            checkout_id, (buyer or {}).get("email"),
        )
        store = registry.merchant_for_checkout(checkout_id).store
        return _start_payment(store, checkout_id, buyer)

    @mcp.tool()
    async def complete_checkout(
        checkout_id: str,
        payment_data: PaymentInstrument | None = None,
        risk_signals: dict | None = None,
    ) -> CompleteCheckoutResult:
        """Validate and execute payment, then place the order.

        ``payment_data`` is the UCP payment instrument. It is optional in the
        signature because an ADK consumer injects it out-of-band (from the A2A
        message) rather than letting the LLM produce it; a raw MCP consumer
        passes it directly. Business outcomes (approved/declined/redirect/
        pending) come back as a typed CompleteCheckoutResult; operational
        failures (PSP outage, misconfiguration) propagate as an MCP error.
        """
        if payment_data is None:
            raise ValueError("payment_data is required to complete checkout")

        logger.info(
            "[MCP-SERVER] complete_checkout checkout_id=%s handler=%s",
            checkout_id, getattr(payment_data.root, "handler_id", None),
        )
        store = registry.merchant_for_checkout(checkout_id).store
        checkout = store.get_checkout(checkout_id)
        if checkout is None:
            raise ValueError(f"Checkout '{checkout_id}' not found")

        result = await payment_processor.process_payment(
            payment_data,
            risk_signals,
            checkout_id=checkout_id,
            amount=_checkout_total_amount(checkout),
            currency=checkout.currency,
            buyer_email=checkout.buyer.email if checkout.buyer else None,
            description=f"Checkout {checkout_id}",
        )
        logger.info(
            "[MCP-SERVER] complete_checkout result checkout_id=%s status=%s",
            checkout_id, result.status.value,
        )

        if result.status is PaymentStatus.APPROVED:
            if result.psp_operation_id:
                store.record_payment_operation(checkout_id, result.psp_operation_id)
            # Persist the paying instrument on the checkout before placing the
            # order so the order record keeps a consistent payment snapshot.
            checkout.payment.selected_instrument_id = payment_data.root.id
            checkout.payment.instruments = [payment_data]
            placed = store.place_order(
                checkout_id,
                instrument=payment_data,
                psp_operation_id=result.psp_operation_id,
            )
            return CompleteCheckoutSuccess(checkout=placed)

        if result.redirect_url:
            # Park the checkout before handing the URL over: an escalated
            # checkout must carry continue_url to be in spec, and the
            # instrument must be on it before the outcome is known. Still no
            # place_order: the browser coming back is not an authorization.
            escalated = store.mark_awaiting_authentication(
                checkout_id,
                continue_url=result.redirect_url,
                instrument=payment_data,
            )
            return CompleteCheckoutRedirect(
                redirect_url=result.redirect_url,
                psp_operation_id=result.psp_operation_id,
                message=result.message or "3DS challenge required.",
                checkout=escalated,
            )

        if result.status is PaymentStatus.PENDING:
            # Async outcome: do NOT place the order; the webhook will, and the
            # consumer observes it by re-polling get_checkout.
            return CompleteCheckoutPending(
                psp_operation_id=result.psp_operation_id,
                message=result.message or "Payment pending; awaiting confirmation.",
            )

        return CompleteCheckoutError(message=result.message or "Payment failed.")

    register_npg_gateway_tools(mcp)
    return mcp
