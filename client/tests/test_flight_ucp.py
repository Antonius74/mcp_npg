from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from examples.flight_booking import ucp_server


@pytest.fixture(autouse=True)
def reset_demo_state():
    ucp_server.FLIGHTS["AZ100"]["price"] = 25900
    ucp_server.CHECKOUTS.clear()
    ucp_server.IDEMPOTENCY.clear()


def ucp_headers(key: str):
    return {
        "UCP-Agent": 'profile="http://platform.local/.well-known/ucp"',
        "Request-Id": "test-request",
        "Idempotency-Key": key,
    }


def test_profile_advertises_checkout_and_catalog_search():
    with TestClient(ucp_server.app) as client:
        response = client.get("/.well-known/ucp")
    assert response.status_code == 200
    capabilities = response.json()["ucp"]["capabilities"]
    assert "dev.ucp.shopping.checkout" in capabilities
    assert "dev.ucp.shopping.catalog.search" in capabilities


def test_catalog_search_returns_flight_and_applies_price_filter():
    with TestClient(ucp_server.app) as client:
        found = client.post("/ucp/v1/catalog/search", json={
            "query": "Roma Londra",
            "context": {"currency": "EUR"},
        })
        over_budget = client.post("/ucp/v1/catalog/search", json={
            "query": "Roma Londra",
            "context": {"currency": "EUR"},
            "filters": {"price": {"max": 20000}},
        })
    assert found.status_code == 200
    assert found.json()["products"][0]["id"] == "AZ100"
    assert found.json()["products"][0]["price_range"]["min"] == {"amount": 25900, "currency": "EUR"}
    assert over_budget.json()["products"] == []


def test_checkout_create_and_complete_require_idempotency_and_return_order():
    with TestClient(ucp_server.app) as client:
        created = client.post(
            "/ucp/v1/checkout-sessions",
            headers=ucp_headers("checkout-create-1"),
            json={"line_items": [{"item": {"id": "AZ100"}, "quantity": 1}]},
        )
        checkout = created.json()
        completed = client.post(
            f"/ucp/v1/checkout-sessions/{checkout['id']}/complete",
            headers=ucp_headers("checkout-complete-1"),
            json={},
        )
    assert created.status_code == 201
    assert completed.status_code == 200
    assert completed.json()["status"] == "completed"
    assert completed.json()["order"]["id"].startswith("ORD-")


def test_idempotency_replays_same_create_and_rejects_changed_body():
    with TestClient(ucp_server.app) as client:
        first = client.post(
            "/ucp/v1/checkout-sessions",
            headers=ucp_headers("same-key"),
            json={"line_items": [{"item": {"id": "AZ100"}, "quantity": 1}]},
        )
        replay = client.post(
            "/ucp/v1/checkout-sessions",
            headers=ucp_headers("same-key"),
            json={"line_items": [{"item": {"id": "AZ100"}, "quantity": 1}]},
        )
        conflict = client.post(
            "/ucp/v1/checkout-sessions",
            headers=ucp_headers("same-key"),
            json={"line_items": [{"item": {"id": "AZ100"}, "quantity": 2}]},
        )
    assert first.status_code == replay.status_code == 201
    assert first.json()["id"] == replay.json()["id"]
    assert conflict.status_code == 409


def test_checkout_write_rejects_missing_protocol_headers():
    with TestClient(ucp_server.app) as client:
        response = client.post(
            "/ucp/v1/checkout-sessions",
            json={"line_items": [{"item": {"id": "AZ100"}, "quantity": 1}]},
        )
    assert response.status_code == 400
