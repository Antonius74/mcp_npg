# NPG MCP Server

Servizio MCP Streamable HTTP per le API Nexi NPG/XPay. Le credenziali gateway arrivano dal client per richiesta; il server usa `NPG_MCP_AUTH_TOKEN` per l'autenticazione MCP.

```bash
cd server
cp env.example .env
# Imposta NPG_MCP_AUTH_TOKEN nel file .env
uv sync
uv run npg-mcp-server
```

Endpoint: `http://127.0.0.1:8082/mcp`. Il [README principale](../README.md) contiene il riferimento completo agli strumenti, gli esempi Python, sicurezza e deployment.

Le variabili AP2 e i requisiti dei trust store sono descritti nella sezione AP2 del [README principale](../README.md). Il database AP2 usa `/data/ap2.sqlite3`; monta un volume persistente in Docker. Il server non include un Credential Provider e il tool con PAN/CVV è PCI scoped.

Test server completi (le chiamate Nexi sono simulate):

```bash
uv run pytest -q
uv run ruff check src tests
```
