# NPG MCP Server

Questa cartella contiene esclusivamente il servizio MCP che espone gli strumenti gateway Nexi NPG/XPay e inoltra le chiamate alle API Nexi.

Il server **non conserva né configura credenziali gateway**. Il merchant client aggiunge `X-NPG-API-Key` e, per i flussi legacy, i relativi header a ogni richiesta MCP. Il server usa `NPG_MCP_AUTH_TOKEN` solo per autenticare l'accesso al servizio MCP: è distinto dalla chiave Nexi.

## Avvio

```bash
cd server
cp env.example .env
# Impostare NPG_MCP_AUTH_TOKEN in .env per proteggere il servizio
uv sync
uv run npg-mcp-server
```

Endpoint MCP: `http://127.0.0.1:8082/mcp`. Consultare [guida di integrazione](docs/integration.md) per tool, argomenti e confini delle credenziali.

Per provare il server con l'interfaccia Ollama, consultare [client/README.md](../client/README.md).

## Docker

Eseguire il build dalla cartella `server/`:

```bash
cd server
docker build -t mcp-npg .
docker run --rm -p 8082:8082 -e NPG_MCP_AUTH_TOKEN="$NPG_MCP_AUTH_TOKEN" mcp-npg
```

Il container non contiene credenziali Nexi; il client le invia per richiesta. Per un accesso remoto pubblicare il servizio dietro HTTPS e impostare un token MCP robusto.
