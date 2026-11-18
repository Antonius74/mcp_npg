# NPG Commerce MCP Server (`mcp_npg`)

MCP server that exposes merchant shopping tools from the [Universal Commerce
Protocol (UCP)](https://ucp.dev) and the Nexi **NPG/XPay payment gateway** over
**Streamable HTTP**. It supports PrestaShop checkout as well as the wider
gateway surface: REST v1, Hosted Payment Page, Pay-by-Link, Build, Server-to-
Server, legacy checkout/Back Office/recurring services, and notification MAC
verification.

This implementation integrates with PrestaShop 8 through the `ucpconnector`
module. The store adapter can be replaced with another commerce backend while
keeping the MCP tools and payment processor, or removed when only the NPG
payment integration is needed.

It is the merchant side of an agentic-commerce demo: a business agent (LLM)
calls these tools to search the catalog, build a cart, collect the delivery
address and pay.

```
  Business agent                 UCP Merchant MCP server                 PrestaShop
 ┌──────────────┐  MCP / HTTP   ┌────────────────────────────┐  REST   ┌──────────────────────┐
 │ MCP client   │ ────────────► │ s2s_auth.py  JWT gate      │ ──────► │ ucpconnector module  │
 │              │  Bearer JWT   │ server.py    UCP tools     │         │  /ucp/*  /ucp-catalog│
 └──────────────┘    (RS256)    │ prestashop_store.py        │ ──────► │ Webservice API /api  │
                                │ payments/    handlers+PSP  │         │  (address book)      │
                                └─────────────┬──────────────┘         └──────────────────────┘
                                              │ REST
                                              ▼
                                        Nexi NPG API
```

## MCP tools

The MCP endpoint is `http://<host>:<port>/mcp`. The process also serves an
unauthenticated liveness endpoint at `http://<host>:<port>/healthz`; it returns
`{"status":"ok","service":"ucp-merchant-mcp"}`.

| Tool | Purpose |
|---|---|
| `search_shopping_catalog` | Products by id, in schema.org shape (`Product` / `ProductGroup` with variants, price, stock). |
| `add_to_checkout` | Add a purchasable product (variant) id; creates the checkout on the first call. |
| `remove_from_checkout` | Remove a product from the checkout. |
| `update_checkout` | Change the quantity of a product. |
| `get_checkout` | Read a checkout. |
| `update_customer_details` | Apply the delivery address chosen by the user, then start payment. |
| `start_payment` | Move the checkout to `ready_for_complete`, or report what is missing. |
| `complete_checkout` | Charge the UCP payment instrument and place the order on PrestaShop. |

The server also registers these gateway tools. They use server-side configured
credentials; do not pass API keys or MAC secrets through prompts.

| Tool | Gateway service | Notes |
|---|---|---|
| `npg_rest_call` | XPay REST v1 passthrough | Documented merchant-enabled paths for orders, operations, refunds/captures/cancels, payment methods, contracts, Build, Pay-by-Link, and enabled Disputeless APIs. PAN/CVV fields are rejected. |
| `npg_create_hpp_order` | Hosted Payment Page | Creates a hosted checkout session. |
| `npg_create_paybylink` | Pay-by-Link | Creates a customer payment link. |
| `npg_create_build_order` | XPay Build | Card entry stays in Nexi-hosted iframes. |
| `npg_legacy_simple_payment` | Legacy Simple Payment | Returns a signed browser form; payment starts only when the customer browser submits it. |
| `npg_legacy_backoffice` | Legacy Back Office | Capture, void/refund, order details, and order report. |
| `npg_legacy_notification_mac` | Legacy notification helper | Calculates the expected MAC for constant-time comparison in merchant code. |
| `npg_s2s_init`, `npg_s2s_pay` | Direct Server-to-Server | Direct PAN/CVV service; tools are omitted from the MCP catalog unless `NPG_ENABLE_PCI_TOOLS=true`. Requires a PCI-scoped SAQ D backend and Nexi enablement. |
| `npg_legacy_contract_payment` | Legacy stored-card recurring | Charges a previously stored contract; tool is omitted unless `NPG_ENABLE_LEGACY_CONTRACT_CHARGES=true`. |

The REST passthrough supports the documented resources available to the
merchant's product and contract. Typical path families include:

| Resource family | Path examples |
|---|---|
| Orders and payment initialization | `/orders`, `/orders/{orderId}`, `/orders/mit`, `/orders/card_verification`, `/orders/moto`, `/orders/googlepay` |
| Operations | `/operations`, `/operations/{operationId}`, `/operations/{operationId}/captures`, `/operations/{operationId}/refunds`, `/operations/{operationId}/cancels` |
| Pay-by-Link | `/orders/paybylink`, `/orders/paybylink/{linkId}`, `/orders/paybylink/{linkId}/renewals`, `/paybylink/{linkId}/cancels` |
| Build | `/orders/build`, `/build/finalize_payment`, `/build/cancel`, `/build/state`, `/build/cardData`, `/build/integrity`, `/build/confirm_payment` |
| Payment methods and contracts | `/payment_methods`, `/contracts/customers/{customerId}`, `/contracts/{contractId}/deactivation` |
| Disputeless (if enabled) | `/terms_and_conditions`, `/incrementals`, `/delay_charges`, `/no_shows`, `/reservations`, `/structures`, `/structure_conditions`, `/custom_fields` |

These route families are examples, not a guarantee that all operations are
enabled for a merchant. Nexi authorization and the merchant contract decide
which API calls succeed. The generic tool is pinned to Nexi's configured API
origin and does not accept an arbitrary host.

## Payment handlers

`complete_checkout` routes the instrument by its `handler_id`:

| Handler | Flow | Nexi endpoint |
|---|---|---|
| `google_pay` | Google Pay token (gateway tokenization), charged server side. | `POST /orders/googlepay` |
| `nexi` + credential `nexi_contract` | MIT on a stored contract, buyer not present, no SCA. | `POST /orders/mit` |
| `nexi` + credential `nexi_contract_cit` | CIT on a stored contract: returns a hosted page for the 3DS challenge; the outcome is then read with `GET /orders/{orderId}`. | `POST /orders/hpp` |
| `mock_payment_handler` | Test-only handler, used only when an instrument asks for it explicitly. | none |

`nexi` and `google_pay` are registered only when `NEXI_XPAY_API_KEY` is set.
There is no silent fallback: an unregistered handler makes the payment fail.

## Requirements

- Python 3.10+ (the Docker image uses 3.13)
- [uv](https://docs.astral.sh/uv/)
- A PrestaShop 8 shop with the `ucpconnector` module installed
- PrestaShop Webservice API and a key if address-book features are needed
- Nexi XPay credentials to enable real Nexi and Google Pay payment handlers
- The business agent's RS256 public key

## Configuration

All configuration comes from environment variables.
[`env.example`](env.example) lists and explains every variable the server
reads. Credentials are not in the repository and are provided separately.

Minimum set for a working deployment:

| Variable | Notes |
|---|---|
| `S2S_JWT_PUBLIC_KEY` | Base64-encoded PEM. Without it the server does not start. |
| `PRESTASHOP_UCP_BASE` | Shop root URL. Without it the server does not start. |
| `PRESTASHOP_WS_BASE`, `PRESTASHOP_WS_KEY` | Optional address book; the key is also used for connector authentication when configured by the module. |
| `NEXI_XPAY_API_KEY` | Test REST key, used by the payment handlers and test gateway tools. |
| `NEXI_XPAY_RESULT_URL`, `NEXI_XPAY_CANCEL_URL` | Buyer redirect targets for hosted 3DS checkout. |
| `NEXI_XPAY_PRODUCTION_API_KEY` | Optional production API key for gateway tools. Production operations fail closed if it is missing. |

Create a dedicated RSA key pair for the business-agent-to-merchant trust
relationship. Give the agent the private key and configure this server with the
base64-encoded public PEM. Never put the private key in this repository.

```bash
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out agent-private.pem
openssl pkey -in agent-private.pem -pubout -out agent-public.pem
base64 < agent-public.pem | tr -d '\n'
```

Put the final command's output in `S2S_JWT_PUBLIC_KEY` in the runtime secret
store. The agent must issue RS256 tokens with issuer `ucp-business-agent`,
audience `merchant-mcp`, and valid `iat` / `exp` claims. Adjust the issuer and
audience on both sides together if you override the defaults.

## Run locally

```bash
uv sync
cp env.example .env      # then fill in the values
uv run merchant_mcp
```

`.env` is loaded at startup and is git-ignored.

## MCP client example

The endpoint uses Streamable HTTP. Clients must send a short-lived RS256 bearer
JWT issued by the trusted business agent. For example, the Python MCP SDK can
connect as follows:

```python
import asyncio
import os

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client


async def main():
    headers = {"Authorization": f"Bearer {os.environ['MERCHANT_MCP_TOKEN']}"}
    async with streamablehttp_client(
        os.getenv("MERCHANT_MCP_URL", "http://localhost:8082/mcp"),
        headers=headers,
    ) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            print([tool.name for tool in tools.tools])
            result = await session.call_tool(
                "search_shopping_catalog", {"query": "coffee"}
            )
            for item in result.content:
                if getattr(item, "text", None):
                    print(item.text)


asyncio.run(main())
```

See [docs/integration.md](docs/integration.md) for the checkout flow,
credential handling, and the responsibilities of the calling agent.

## Tests

```bash
uv run pytest
uv run ruff check .
```

The tests need no external service. The MCP tool tests run the real
`PrestaShopStore` against an in-memory fake of the `ucpconnector` module
(`tests/conftest.py`), and Nexi is replaced by fakes and `httpx.MockTransport`.

## Docker

```bash
docker build -t mcp-npg .
docker run --rm -p 8082:8082 --env-file .env mcp-npg
```

The image binds `0.0.0.0:8082`, runs as a non-root user and contains no `.env`:
every variable must be provided at runtime.

## Deployment notes

- **Secrets**: inject `NEXI_XPAY_API_KEY`, `NEXI_XPAY_PRODUCTION_API_KEY`,
  `NEXI_GOOGLEPAY_API_KEY`, `PRESTASHOP_WS_KEY` and the legacy MAC key from a
  secret store (e.g. Azure Key Vault references), not as plain configuration.
- **Ingress**: expose port `8082` and terminate TLS at the platform ingress.
  The business agent must reach `https://<host>/mcp`.
- **Health probes**: `GET /healthz` is unauthenticated and can be used as an
  HTTP liveness probe. It checks that the process is answering, not that
  PrestaShop or Nexi are reachable.
- **Single replica**: the checkout-to-merchant index, the PSP operation ids and
  the pending 3DS state are kept in memory. Run one instance and avoid restarts
  during a checkout. With several replicas or a restart, the next tool call on
  an existing checkout fails with `Unknown checkout`.
- **Outbound network**: the container needs to reach the PrestaShop shop and the
  Nexi XPay API.
- **Logging**: logs go to stderr (stdout/stderr collection of the platform).

## Project layout

```
src/merchant_mcp/
  __main__.py              entry point: loads .env, wraps the app in the JWT gate, runs uvicorn
  server.py                MCP tool definitions
  s2s_auth.py              server-to-server JWT verification (ASGI middleware)
  merchants.py             merchant registry, builds the PrestaShop store
  prestashop_store.py      store adapter over the ucpconnector UCP REST API
  address_book.py          customer addresses via the PrestaShop Webservice API
  prestashop_ws/client.py  minimal PrestaShop Webservice HTTP client
  payments/
    processor.py, registry.py      handler resolution and payment orchestration
    handlers/                      google_pay.py, nexi.py, mock.py
    psp/nexi/                      settings, HTTP client, payload builders, response parsers, gateway
tests/                     unit tests
```

## UCP capabilities

This server does not publish a UCP profile and does not negotiate
capabilities: that is the business agent's job. It relays the checkout
returned by the `ucpconnector` module and validates it against the UCP
fulfillment checkout schema.

## Service boundaries

This repository provides the merchant MCP service and its Docker image. It
does not include a browser-based shopping console: a business agent or MCP
client drives catalog, checkout, address, and payment tools. The private
PrestaShop and Nexi credentials remain server-side. The service accepts only
JWT-authenticated MCP requests, except for the liveness endpoint.

## Gateway safety and production rollout

All MCP routes are behind the RS256 agent JWT gate. Keep payment credentials in
the service secret store. The business agent must apply human or application
approval before dispatching a charge, capture, refund, cancellation, recurring
charge, or any REST mutation. Do not expose `npg_rest_call` as an unrestricted
LLM tool without such an approval policy.

The default payment key is used for test calls. Configure
`NEXI_XPAY_PRODUCTION_API_KEY` separately before selecting `environment="production"`.
Direct S2S tools that accept PAN/CVV and the legacy saved-contract charge tool
are disabled and absent from `tools/list` unless their respective explicit
feature flag is enabled. Keep both disabled on shared or internet-facing MCP
servers. Raw PAN/CVV must never enter a conversational prompt or model context.

Legacy Back Office and recurring services require the separate terminal,
alias, and MAC key configuration documented in [`env.example`](env.example).
The legacy MAC key must be mounted as a read-only runtime secret.
