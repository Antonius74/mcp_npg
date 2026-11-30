"""Tiny UCP Checkout REST merchant and deterministic mock flight inventory."""

from __future__ import annotations

import os
import uuid
import hashlib
import json
import time
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

UCP_VERSION = "2026-08-25"
BASE_URL = os.getenv("FLIGHT_UCP_URL", "http://127.0.0.1:8083")
MERCHANT_ID = "flight-demo"
FLIGHTS: dict[str, dict[str, Any]] = {
    "AZ100": {
        "id": "AZ100",
        "origin": "Roma FCO",
        "destination": "Londra LHR",
        "departure": "2026-12-15T09:30:00+01:00",
        "price": 25900,
        "currency": "EUR",
    }
}
CHECKOUTS: dict[str, dict[str, Any]] = {}
IDEMPOTENCY: dict[str, tuple[str, int, int, dict[str, Any]]] = {}


def idempotent_result(request: Request, body: dict[str, Any]) -> JSONResponse | None:
    key = request.headers.get("idempotency-key")
    request_id = request.headers.get("request-id")
    agent = request.headers.get("ucp-agent")
    if not key or not request_id or not agent:
        return JSONResponse({"code": "missing_required_header", "content": "UCP-Agent, Request-Id and Idempotency-Key are required for writes"}, status_code=400)
    now = int(time.time())
    for old_key, cached in list(IDEMPOTENCY.items()):
        if now - cached[1] > 24 * 60 * 60:
            del IDEMPOTENCY[old_key]
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    previous = IDEMPOTENCY.get(key)
    if previous:
        if previous[0] != digest:
            return JSONResponse({"code": "idempotency_conflict", "content": "Idempotency-Key reused with a different request body"}, status_code=409)
        return JSONResponse(previous[3], status_code=previous[2], headers={"UCP-Version": UCP_VERSION})
    return None


def remember_result(request: Request, body: dict[str, Any], status: int, result: dict[str, Any]) -> None:
    key = request.headers["idempotency-key"]
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    IDEMPOTENCY[key] = (digest, int(time.time()), status, result)


def ucp_profile(_: Request) -> JSONResponse:
    return JSONResponse({
        "ucp": {
            "version": UCP_VERSION,
            "services": {
                "dev.ucp.shopping": [{
                    "version": UCP_VERSION,
                    "spec": f"https://ucp.dev/{UCP_VERSION}/specification/overview/",
                    "transport": "rest",
                    "endpoint": f"{BASE_URL}/ucp/v1",
                    "schema": f"https://ucp.dev/{UCP_VERSION}/services/shopping/rest.openapi.json",
                }]
            },
            "capabilities": {
                "dev.ucp.shopping.checkout": [{
                    "version": UCP_VERSION,
                    "spec": f"https://ucp.dev/{UCP_VERSION}/specification/shopping/checkout/",
                    "schema": f"https://ucp.dev/{UCP_VERSION}/schemas/shopping/checkout.json",
                }],
                "dev.ucp.shopping.catalog.search": [{
                    "version": UCP_VERSION,
                    "spec": f"https://ucp.dev/{UCP_VERSION}/specification/shopping/catalog/search",
                    "schema": f"https://ucp.dev/{UCP_VERSION}/schemas/shopping/catalog_search.json",
                }],
            },
            "payment_handlers": {},
        }
    })


def flight(_: Request) -> JSONResponse:
    return JSONResponse(FLIGHTS["AZ100"])


async def catalog_search(request: Request) -> JSONResponse:
    body = await request.json()
    query = str(body.get("query", "")).strip().lower()
    filters = body.get("filters", {})
    price_filter = filters.get("price", {}) if isinstance(filters, dict) else {}
    max_price = price_filter.get("max") if isinstance(price_filter, dict) else None
    offer = FLIGHTS["AZ100"]
    searchable = " ".join([
        offer["id"], offer["origin"], offer["destination"],
        "roma rome london lond ra londra fco lhr volo flight".replace(" ", ""),
    ]).lower()
    query_matches = not query or all(term in searchable for term in query.split())
    price_matches = max_price is None or offer["price"] <= int(max_price)
    products = []
    if query_matches and price_matches:
        title = f"Volo {offer['origin']} → {offer['destination']} · {offer['departure']}"
        price = {"amount": offer["price"], "currency": offer["currency"]}
        products.append({
            "id": offer["id"],
            "title": title,
            "description": {"plain": "Volo demo diretto, un passeggero. Prezzo di esempio aggiornato dal feed simulato."},
            "url": f"{BASE_URL}/demo/flight",
            "price_range": {"min": price, "max": price},
            "variants": [{"id": offer["id"], "title": title, "price": price}],
        })
    return JSONResponse({
        "ucp": {
            "version": UCP_VERSION,
            "capabilities": {"dev.ucp.shopping.catalog.search": [{"version": UCP_VERSION}]},
        },
        "products": products,
        "pagination": {"has_next_page": False, "total_count": len(products)},
    })


async def simulate_price_drop(request: Request) -> JSONResponse:
    body = await request.json()
    target = int(body.get("target_amount", 0))
    if target <= 0:
        return JSONResponse({"error": "target_amount must be positive minor units"}, status_code=400)
    offer = FLIGHTS["AZ100"]
    # The endpoint simulates a fare alert for a local demo; a real merchant would
    # update this value from a GDS/airline inventory source.
    offer["price"] = min(offer["price"], max(1000, target - 100))
    return JSONResponse(offer)


async def create_checkout(request: Request) -> JSONResponse:
    body = await request.json()
    cached = idempotent_result(request, body)
    if cached:
        return cached
    offer = FLIGHTS["AZ100"]
    quantity = int(body.get("line_items", [{}])[0].get("quantity", 1))
    if quantity != 1:
        return JSONResponse({"error": "this flight demo supports one passenger"}, status_code=400)
    checkout_id = f"flight-{uuid.uuid4().hex[:16]}"
    amount = offer["price"]
    checkout = {
        "ucp": {
            "version": UCP_VERSION,
            "capabilities": {"dev.ucp.shopping.checkout": [{"version": UCP_VERSION}]},
            "payment_handlers": {},
        },
        "id": checkout_id,
        "merchant": {"id": MERCHANT_ID, "name": "Aero Demo"},
        "line_items": [{
            "id": "flight-az100",
            "item": {"id": offer["id"], "title": f"{offer['origin']} → {offer['destination']} · {offer['departure']}", "price": amount},
            "quantity": 1,
            "totals": [{"type": "total", "amount": amount}],
        }],
        "status": "ready_for_complete",
        "currency": offer["currency"],
        "totals": [{"type": "subtotal", "amount": amount}, {"type": "total", "amount": amount}],
        "links": [],
    }
    CHECKOUTS[checkout_id] = checkout
    remember_result(request, body, 201, checkout)
    return JSONResponse(checkout, status_code=201, headers={"UCP-Version": UCP_VERSION})


async def get_checkout(request: Request) -> JSONResponse:
    checkout = CHECKOUTS.get(request.path_params["checkout_id"])
    if checkout is None:
        return JSONResponse({"error": "checkout not found"}, status_code=404)
    return JSONResponse(checkout, headers={"UCP-Version": UCP_VERSION})


async def update_checkout(request: Request) -> JSONResponse:
    body = await request.json()
    cached = idempotent_result(request, body)
    if cached:
        return cached
    checkout = CHECKOUTS.get(request.path_params["checkout_id"])
    if checkout is None:
        return JSONResponse({"error": "checkout not found"}, status_code=404)
    # Replace checkout state as required by the UCP REST update binding.
    checkout.update(body)
    remember_result(request, body, 200, checkout)
    return JSONResponse(checkout, headers={"UCP-Version": UCP_VERSION})


async def complete_checkout(request: Request) -> JSONResponse:
    body = await request.json()
    cached = idempotent_result(request, body)
    if cached:
        return cached
    checkout = CHECKOUTS.get(request.path_params["checkout_id"])
    if checkout is None:
        return JSONResponse({"error": "checkout not found"}, status_code=404)
    checkout["status"] = "completed"
    checkout["order"] = {"id": f"ORD-{checkout['id'][-12:]}", "permalink_url": f"{BASE_URL}/orders/{checkout['id']}"}
    remember_result(request, body, 200, checkout)
    return JSONResponse(checkout, headers={"UCP-Version": UCP_VERSION})


async def cancel_checkout(request: Request) -> JSONResponse:
    body = await request.json()
    cached = idempotent_result(request, body)
    if cached:
        return cached
    checkout = CHECKOUTS.get(request.path_params["checkout_id"])
    if checkout is None:
        return JSONResponse({"error": "checkout not found"}, status_code=404)
    checkout["status"] = "canceled"
    remember_result(request, body, 200, checkout)
    return JSONResponse(checkout, headers={"UCP-Version": UCP_VERSION})


app = Starlette(routes=[
    Route("/.well-known/ucp", ucp_profile, methods=["GET"]),
    Route("/demo/flight", flight, methods=["GET"]),
    Route("/demo/flight/simulate-price-drop", simulate_price_drop, methods=["POST"]),
    Route("/ucp/v1/catalog/search", catalog_search, methods=["POST"]),
    Route("/ucp/v1/checkout-sessions", create_checkout, methods=["POST"]),
    Route("/ucp/v1/checkout-sessions/{checkout_id}", get_checkout, methods=["GET"]),
    Route("/ucp/v1/checkout-sessions/{checkout_id}", update_checkout, methods=["PUT"]),
    Route("/ucp/v1/checkout-sessions/{checkout_id}/complete", complete_checkout, methods=["POST"]),
    Route("/ucp/v1/checkout-sessions/{checkout_id}/cancel", cancel_checkout, methods=["POST"]),
])


if __name__ == "__main__":
    uvicorn.run(app, host=os.getenv("FLIGHT_UCP_HOST", "127.0.0.1"), port=int(os.getenv("FLIGHT_UCP_PORT", "8083")))
