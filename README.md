# mcp_npg — Nexi NPG/XPay MCP Server

Standalone [Model Context Protocol](https://modelcontextprotocol.io/) server for merchants integrating Nexi NPG/XPay payment services with LLM applications. It uses Streamable HTTP and exposes gateway tools without an ecommerce platform dependency.

The service keeps Nexi credentials on the server. Merchant LLM clients authenticate to the MCP endpoint with a separate bearer token. The MCP server then calls the configured Nexi test or production API.

```text
Merchant application / LLM client ── MCP Streamable HTTP ──► mcp_npg ── REST ──► Nexi NPG/XPay
             │                            Bearer token             │         API key stays here
             └── approval policy for payment actions ──────────────┘
```

## Gateway capabilities

| Tool | Purpose |
|---|---|
| `npg_get_order` | Read order state by merchant order ID. |
| `npg_get_operation` | Read operation state. |
| `npg_list_payment_methods` | Read payment methods available to the merchant. |
| `npg_get_paybylink` | Read Pay-by-Link state. |
| `npg_rest_call` | Call documented, merchant-enabled REST v1 paths: orders, operations, captures/refunds/cancellations, contracts, payment methods, Build, Pay-by-Link, and enabled Disputeless resources. Fixed Nexi origin; cardholder fields rejected. |
| `npg_create_hpp_order` | Create a Hosted Payment Page order. |
| `npg_create_paybylink` | Create a Pay-by-Link order. |
| `npg_create_build_order` | Create a Build session; card entry stays in Nexi-hosted iframes. |
| `npg_legacy_simple_payment` | Prepare a signed legacy browser form; payment starts only when the buyer's browser submits it. |
| `npg_legacy_backoffice` | Capture, void/refund, order details, and order reports through the legacy Back Office. |
| `npg_legacy_notification_mac` | Calculate the expected legacy notification MAC for comparison by merchant code. |
| `npg_s2s_init`, `npg_s2s_pay` | Direct PAN/CVV Server-to-Server flow. Omitted from `tools/list` unless `NPG_ENABLE_PCI_TOOLS=true`. Only for a PCI DSS SAQ D merchant backend with Nexi enablement. |
| `npg_legacy_contract_payment` | Charge a saved-card contract. Omitted unless `NPG_ENABLE_LEGACY_CONTRACT_CHARGES=true`. Requires the applicable customer consent. |

REST resource path examples include `/orders`, `/orders/{orderId}`, `/operations/{operationId}`, `/operations/{operationId}/captures`, `/operations/{operationId}/refunds`, `/orders/paybylink`, `/orders/build`, `/payment_methods`, `/contracts`, and merchant-enabled Disputeless resources. The merchant contract determines which Nexi routes are enabled. See [Gateway integration guide](docs/integration.md) for tool payloads and route families.

## Requirements

- Python 3.10+ or Docker
- [uv](https://docs.astral.sh/uv/) for local installation
- Nexi XPay test credentials; production credentials are configured separately
- A merchant-generated `NPG_MCP_AUTH_TOKEN` for MCP clients
- Public HTTPS MCP URL for remote provider connectors; local clients can use localhost

## Configure and run

```bash
uv sync
cp env.example .env
```

Generate a merchant-to-MCP bearer token and add it to `.env`:

```bash
python -c 'import secrets; print(secrets.token_urlsafe(48))'
```

Set `NPG_MCP_AUTH_TOKEN` and `NEXI_XPAY_TEST_API_KEY`. For production, set `NEXI_XPAY_PRODUCTION_API_KEY` separately. The service selects the API key using each tool's `environment` argument; production calls fail closed if the production key is absent.

```bash
uv run mcp_npg
```

The MCP endpoint is `http://localhost:8082/mcp`. Liveness is `http://localhost:8082/healthz` and does not require authentication. Do not expose the service directly to the internet without HTTPS, network controls, and a managed bearer token.

### Docker

```bash
docker build -t mcp-npg .
docker run --rm -p 8082:8082 --env-file .env mcp-npg
```

The image runs as a non-root user and binds `0.0.0.0:8082`. It does not contain `.env` or merchant credentials.

## Call a tool from a Python MCP client

The included client lists the gateway tools or invokes one by name. The token is read from the environment, not from the LLM prompt or command line:

```bash
export NPG_MCP_URL="http://localhost:8082/mcp"
export NPG_MCP_AUTH_TOKEN="<npg-mcp-token>"
python client.py
```

Example read and test calls:

```bash
python client.py npg_get_order '{"environment":"test","order_id":"ORDER1001"}'
python client.py npg_rest_call '{"environment":"test","method":"GET","path":"/operations/OP123"}'
python client.py npg_create_hpp_order '{"environment":"test","order_id":"ORDER1002","amount":"1000","currency":"EUR","description":"Test order","notification_url":"https://merchant.example/npg/notify","return_url":"https://merchant.example/npg/return","cancel_url":"https://merchant.example/npg/cancel"}'
```

These calls use the Nexi test environment. A Hosted Payment Page tool call creates a test order/session; it does not submit card data. Use a merchant application approval step before every production mutation.

## LLM provider examples

The provider-specific examples are in [LLM clients](docs/llm-clients.md), with runnable Python samples under [`examples/`](examples/):

- OpenAI Responses API remote MCP, with approval required for every call.
- Gemini Interactions API remote MCP, restricted to read-only tools; use an application MCP client for mutations.
- Anthropic Messages API remote MCP, restricted to read-only tools; use an application MCP client for mutations.
- Ollama local model with an MCP client-side tool loop and explicit confirmation for mutations.

The NPG MCP bearer token authenticates the LLM provider or merchant client to this service. The Nexi REST API key never leaves the service. Remote providers must be allowed by the merchant's data and network policies; for Ollama, the example keeps MCP calls in the merchant application.

## Payment action controls

Creating an order or payment session, capturing, refunding, cancelling, and recurring charges can affect merchant operations or move money. The merchant application must review the requested tool, arguments, environment, order, and amount before dispatch. OpenAI's example uses `require_approval="always"`; Gemini and Anthropic examples only enable named read-only tools because their direct MCP connectors do not provide an equivalent per-call approval parameter. Ollama runs locally and shows a command-line approval gate. For production write tools on any provider, use an application-controlled MCP client and approval workflow.

Never put PAN, CVV/CVC, expiry data, API keys, saved-card contract secrets, or Google Pay tokens in prompts. Keep `NPG_ENABLE_PCI_TOOLS` and `NPG_ENABLE_LEGACY_CONTRACT_CHARGES` disabled for LLM-facing endpoints.

## Configuration reference

[`env.example`](env.example) documents every variable. Important values:

| Variable | Purpose |
|---|---|
| `NPG_MCP_AUTH_TOKEN` | Required bearer credential for MCP requests. |
| `NEXI_XPAY_TEST_API_KEY` | Test REST key. Falls back to `NEXI_XPAY_API_KEY` for compatibility. |
| `NEXI_XPAY_PRODUCTION_API_KEY` | Production REST key; never falls back to test credentials. |
| `NPG_RETURN_URL`, `NPG_CANCEL_URL`, `NPG_NOTIFICATION_URL` | Merchant callback URLs supplied by the application when preparing payment sessions. |
| `XPAY_DEFAULT_TERMINAL`, `XPAY_DEFAULT_ALIAS`, `XPAY_LEGACY_MAC_KEY_FILE` | Legacy service credentials and read-only secret file. |
| `NPG_ENABLE_PCI_TOOLS` | Enables direct S2S PAN/CVV tools when set to `true`. Disabled by default. |
| `NPG_ENABLE_LEGACY_CONTRACT_CHARGES` | Enables stored-contract charge tool when set to `true`. Disabled by default. |

## Project layout

```text
src/mcp_npg/
  __main__.py       HTTP service entry point
  auth.py           Bearer-token middleware
  server.py         FastMCP server setup
  npg_gateway.py    Nexi REST, SVS, and legacy tool implementations
client.py           MCP client for tool discovery and invocation
docs/               Merchant setup and LLM provider guides
examples/           Provider-specific runnable examples
```
