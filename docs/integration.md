# Merchant gateway integration

This MCP service is the merchant-facing adapter to Nexi NPG/XPay. It contains no CMS or storefront integration. The LLM client connects to `/mcp`; the MCP server chooses the fixed Nexi environment endpoint and injects the matching Nexi API key server-side.

```text
Merchant LLM application -- Authorization: Bearer <NPG_MCP_AUTH_TOKEN> --> mcp_npg
                                                                         |
                                               X-Api-Key: <NEXI_XPAY_*_API_KEY>
                                                                         v
                                                                    Nexi NPG
```

## Tool catalogue and call shapes

All examples below use `environment="test"`. Amounts for REST payment requests are integer minor units: `1000` means EUR 10.00. Keep production credentials and operations isolated from test.

### Read-only tools

`npg_get_order`:

```json
{"environment":"test","order_id":"ORDER1001"}
```

`npg_get_operation`:

```json
{"environment":"test","operation_id":"OP123"}
```

`npg_list_payment_methods`:

```json
{"environment":"test","currency":"EUR"}
```

`npg_get_paybylink`:

```json
{"environment":"test","link_id":"LINK123"}
```

### Payment session tools

`npg_create_hpp_order` creates a hosted order and returns the Nexi payment-session/redirect data. Card entry takes place on the hosted Nexi page.

```json
{
  "environment":"test",
  "order_id":"ORDER1002",
  "amount":"1000",
  "currency":"EUR",
  "description":"Test order",
  "notification_url":"https://merchant.example/npg/notify",
  "return_url":"https://merchant.example/npg/return",
  "cancel_url":"https://merchant.example/npg/cancel",
  "customer_email":"buyer@example.com",
  "language":"ita"
}
```

`npg_create_paybylink` creates a payment link request:

```json
{
  "environment":"test",
  "order_id":"ORDER1003",
  "amount":"2500",
  "currency":"EUR",
  "description":"Invoice 1003",
  "notification_url":"https://merchant.example/npg/notify",
  "expiration_date":"2027-01-31"
}
```

`npg_create_build_order` creates a Build session. The buyer enters card information in Nexi-hosted iframes:

```json
{
  "environment":"test",
  "order_id":"ORDER1004",
  "amount":"1200",
  "currency":"EUR",
  "description":"Build test",
  "merchant_url":"https://merchant.example/checkout",
  "notification_url":"https://merchant.example/npg/notify"
}
```

### REST v1 passthrough

`npg_rest_call` supports `GET`, `POST`, `PATCH`, and `DELETE`. The origin is fixed to the Nexi test or production URL; path traversal, absolute URLs, unsupported methods, and cardholder data fields are rejected. The caller supplies the path and the request body from the corresponding Nexi product API documentation.

Read an order:

```json
{"environment":"test","method":"GET","path":"/orders/ORDER1001"}
```

Look up a payment operation:

```json
{"environment":"test","method":"GET","path":"/operations/OP123"}
```

Create a REST HPP order (the dedicated `npg_create_hpp_order` tool is recommended for this flow):

```json
{
  "environment":"test",
  "method":"POST",
  "path":"/orders/hpp",
  "idempotency_key":"ORDER1005-HPP-1",
  "body":{
    "order":{"orderId":"ORDER1005","amount":"1000","currency":"EUR","description":"Test purchase"},
    "paymentSession":{"actionType":"PAY","amount":"1000","language":"ita","captureType":"IMPLICIT","resultUrl":"https://merchant.example/return","cancelUrl":"https://merchant.example/cancel","notificationUrl":"https://merchant.example/notify"}
  }
}
```

Common resource families include:

| Service | REST v1 examples |
|---|---|
| Orders and initiation | `/orders`, `/orders/{orderId}`, `/orders/hpp`, `/orders/mit`, `/orders/card_verification`, `/orders/moto`, `/orders/googlepay` |
| Operations | `/operations`, `/operations/{operationId}`, `/operations/{operationId}/captures`, `/operations/{operationId}/refunds`, `/operations/{operationId}/cancels` |
| Pay-by-Link | `/orders/paybylink`, `/orders/paybylink/{linkId}`, `/orders/paybylink/{linkId}/renewals`, `/paybylink/{linkId}/cancels` |
| Build | `/orders/build`, `/build/finalize_payment`, `/build/cancel`, `/build/state`, `/build/cardData`, `/build/integrity`, `/build/confirm_payment` |
| Payment methods and contracts | `/payment_methods`, `/contracts/customers/{customerId}`, `/contracts/{contractId}/deactivation` |
| Disputeless, when enabled | `/terms_and_conditions`, `/incrementals`, `/delay_charges`, `/no_shows`, `/reservations`, `/structures`, `/structure_conditions`, `/custom_fields` |

Use the exact JSON schema and allowed action for the merchant's Nexi contract. This service does not guarantee that a particular route is enabled for every merchant. It deliberately rejects PAN/CVV and related card fields from the generic REST tool.

### Legacy services

`npg_legacy_simple_payment` prepares, but does not submit, a browser form:

```json
{
  "environment":"test",
  "transaction_code":"DEMO1001",
  "amount":"10.00",
  "return_url":"https://merchant.example/return",
  "cancel_url":"https://merchant.example/cancel",
  "notification_url":"https://merchant.example/notify"
}
```

`npg_legacy_backoffice` supports `capture`, `void_or_refund`, `order_details`, and `list_orders`. For example:

```json
{"environment":"test","operation":"order_details","transaction_code":"DEMO1001"}
```

```json
{"environment":"test","operation":"capture","transaction_code":"DEMO1001","amount":"1000"}
```

`npg_legacy_notification_mac` computes the expected notification MAC from the received fields. Merchant code must compare the received and expected MAC using a constant-time comparison.

`npg_legacy_contract_payment` charges a stored contract and is omitted from the tool catalog unless `NPG_ENABLE_LEGACY_CONTRACT_CHARGES=true`. It requires the `contract_id`, transaction code, amount in EUR minor units, and Nexi group code. Enable only after implementing customer-consent and payment-approval requirements.

### Direct Server-to-Server

`npg_s2s_init` and `npg_s2s_pay` use Nexi's current SVS v2 endpoints. They accept raw card data and are not suitable for LLM exposure. The server omits them from `tools/list` unless `NPG_ENABLE_PCI_TOOLS=true`; enabling them requires an isolated PCI DSS SAQ D merchant application and Nexi approval. Prefer HPP or Build for LLM-driven checkout.

## Authentication and credential boundaries

- `NPG_MCP_AUTH_TOKEN` authenticates the merchant's client to this MCP service using `Authorization: Bearer ...`.
- `NEXI_XPAY_TEST_API_KEY` and `NEXI_XPAY_PRODUCTION_API_KEY` authenticate this service to Nexi using `X-Api-Key`.
- Legacy terminal, alias, and MAC key are separate credentials. The MAC key is loaded from a read-only secret file.
- Never put any credential in a prompt, model-visible tool argument, repository, or log.

For remote model-provider MCP connectors, the provider calls the merchant's public HTTPS endpoint, so the configured MCP bearer token is sent as an authentication header to that provider's service. If that is not allowed by the merchant's data policy, use a merchant-hosted MCP client in the application and connect the model through an approval-gated tool loop instead.

## Production deployment

1. Inject a unique, high-entropy `NPG_MCP_AUTH_TOKEN` and Nexi keys from a secret manager.
2. Set a public HTTPS URL behind an authenticated gateway or network policy. Do not publish an unauthenticated MCP endpoint.
3. Leave the direct S2S and saved-contract feature flags disabled on LLM-facing deployments.
4. Apply an allowlist and per-action confirmation policy before any charge, capture, refund, cancel, recurring charge, or REST mutation.
5. Use idempotency keys where supported, and log merchant order IDs and gateway correlation IDs without logging tokens, PAN/CVV, or MAC keys.
6. Validate test-environment callbacks and error handling before enabling production credentials.
