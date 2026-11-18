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

Test locali (tutti i gateway sono simulati):

```bash
uv run python -m unittest discover -s tests -v
```
