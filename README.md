# mcp_npg

Server MCP e client merchant per integrare i servizi Nexi NPG/XPay con applicazioni LLM. Il repository separa in modo esplicito servizio gateway e componenti client.

```text
client merchant / UI ── MCP + credenziali in header ──► server MCP ── API Nexi ──► NPG/XPay
       │                                                     │
       └── Ollama / OpenAI / Gemini / Anthropic              └── token MCP; nessuna chiave Nexi configurata qui
```

La chiave Nexi viene inserita nel client o nella UI e inviata solo al server MCP nell'header `X-NPG-API-Key`. Il client non la include in prompt, strumenti visibili al modello o argomenti JSON. Per i flussi legacy, terminale, alias e MAC key seguono lo stesso confine client/server. `NPG_MCP_AUTH_TOKEN` è invece il token distinto che il server verifica per autenticare il client.

## Struttura

- [`server/`](server/README.md): server MCP, configurazione, container e guida API. Nessuna chiave di accesso al gateway nell'ambiente server.
- [`client/`](client/README.md): client MCP, CLI, UI di test Ollama e integrazioni LLM.
- [`client/docs/llm-clients.md`](client/docs/llm-clients.md): esempi e flusso tool calling per OpenAI, Gemini, Anthropic e Ollama.
- [`server/docs/integration.md`](server/docs/integration.md): catalogo strumenti e integrazione gateway.

## Avvio rapido

Server (host di test o server merchant):

```bash
cd server
cp env.example .env
# Sostituire NPG_MCP_AUTH_TOKEN con un token casuale robusto
uv sync
uv run npg-mcp-server
```

Client UI (sulla macchina che dispone di Ollama e dei modelli locali):

```bash
cd client
uv sync
uv run streamlit run app.py
```

Aprire l'URL mostrato da Streamlit, inserire endpoint MCP, token MCP e chiave Nexi nei campi della UI, poi caricare gli strumenti. L'URL Ollama può puntare all'istanza locale del client o a un'istanza Ollama raggiungibile su un altro host. La UI elenca i modelli installati su quell'istanza. Le chiamate che modificano lo stato richiedono approvazione in UI.

Per integrazioni custom, iniziare da [`client/mcp_runtime.py`](client/mcp_runtime.py). La guida server descrive strumenti, payload, ambienti test/produzione e requisiti merchant.
