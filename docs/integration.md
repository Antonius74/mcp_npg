# Integration guide

This guide describes how a business agent should use the UCP Merchant MCP
service. The agent owns the user conversation and signs an RS256 bearer token;
the merchant service owns PrestaShop and payment-provider access.

## Request path

```text
Shopper → business agent → HTTPS MCP endpoint → PrestaShop UCP connector
                                               └→ Nexi XPay (when paying)
```

The MCP endpoint is `/mcp` over Streamable HTTP. Each request must include a
short-lived JWT signed by the business agent's private RSA key. The merchant
service verifies its signature, issuer, audience, and time claims before any
MCP tool is reached. `GET /healthz` is the only unauthenticated HTTP route.

## Typical checkout sequence

1. Call `search_shopping_catalog` to find products and purchasable variants.
2. Call `add_to_checkout` with the selected product/variant identifier and
   quantity. Save the returned checkout ID in the agent's session state.
3. Use `get_checkout` to show the current items, totals, and fulfillment state.
4. Ask the shopper for any missing delivery information. Call
   `update_customer_details`, then `start_payment` to validate readiness.
5. Present the payment options available to the checkout. After the shopper
   chooses and authorizes one, call `complete_checkout` with the UCP payment
   instrument.
6. Handle the typed result: success, more information required, or a hosted
   payment redirect for a cardholder verification challenge. For a redirect,
   send the shopper to the returned URL and later refresh checkout state.

The service returns structured UCP checkout data. The business agent should
render the returned totals, messages, and fulfillment destinations instead of
reconstructing state from conversational text.

## Payment behavior

`complete_checkout` uses the instrument's `handler_id` and credential type to
select a server-side handler. The Nexi handler supports stored-contract MIT and
CIT flows; CIT may return a hosted 3DS redirect. Google Pay uses the payment
token delivered by the trusted client integration. The mock handler is
available only when an instrument explicitly selects it and is intended for
tests and development.

Never ask an LLM to collect or retain primary account numbers, CVV/CVC, or
other raw card details. Keep Google Pay tokens and stored-contract identifiers
out of prompts and logs. For production, use a merchant-approved payment
flow, obtain the required customer consent, and configure credentials in a
secret manager. Nexi production enablement and compliance obligations depend
on the merchant's contract and integration model.

## Identity and credential injection

The JWT authenticates the business agent process to this merchant service; it
does not identify a shopper by itself. The trusted agent must derive buyer
identity from its own authenticated session and pass only the appropriate
checkout information. Use short expirations and rotate the agent key pair
through a coordinated rollout.

Keep all of these values outside prompts and source control:

- `S2S_JWT_PUBLIC_KEY` (public verification key; private signing key belongs
  only to the agent)
- `PRESTASHOP_WS_KEY`
- `NEXI_XPAY_API_KEY` and `NEXI_GOOGLEPAY_API_KEY`

`env.example` documents the full configuration surface and defaults. The
server starts without Nexi credentials, but real Nexi and Google Pay handlers
will not be registered.

## Deployment checklist

- Provide all required variables through the platform's secret/configuration
  mechanism; do not bake `.env` into the image.
- Terminate TLS at a trusted ingress and publish only the protected MCP route
  to the business agent.
- Allow outbound traffic from the container to the configured PrestaShop and
  Nexi endpoints.
- Configure `GET /healthz` on port `8082` as a liveness probe.
- Run one replica while checkout mappings and in-progress 3DS state are held
  in process memory. Do not restart during an active checkout.
- Monitor stderr logs, and avoid logging bearer tokens, payment instruments,
  or provider credentials.

For configuration examples and Docker commands, see the repository
[README](../README.md).
